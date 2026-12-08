"""Safe arithmetic expression parser and evaluator for methodology score formulas.

Only ``+ - * /``, parentheses, numeric literals, declared factor-group ids, and
the functions ``round``, ``min``, ``max``, and ``abs`` are permitted. The
expression is parsed via :mod:`ast` and translated either to a scalar
computation or to a vectorized :class:`polars.Expr`. It is never evaluated with
Python's ``eval``.

``round`` uses half-away-from-zero rounding to match spreadsheet
``ROUND(..., n)`` semantics (e.g. 2.5 -> 3, -2.5 -> -3, 33.5 -> 34).
"""

from __future__ import annotations

import ast
from decimal import Decimal, ROUND_HALF_UP
from typing import Iterable, Mapping

import polars as pl

ALLOWED_FUNCTIONS = frozenset({"round", "min", "max", "abs"})
_ALLOWED_BINOPS = (ast.Add, ast.Sub, ast.Mult, ast.Div)
_ALLOWED_UNARYOPS = (ast.UAdd, ast.USub)


class FormulaError(ValueError):
    """Raised when a methodology score formula is syntactically or semantically invalid."""


def round_half_away_from_zero(value: float, ndigits: int = 0) -> float:
    """Spreadsheet ``ROUND(value, ndigits)`` with half-away-from-zero rounding."""
    # Round out IEEE-754 representation dust (e.g. 2.4999999999999996) before
    # converting to Decimal so arithmetic like 31 * 0.8 + 9 * 0.2 matches Excel.
    cleaned = round(float(value), 12)
    dec = Decimal(str(cleaned))
    if ndigits >= 0:
        quantum = Decimal("1") if ndigits == 0 else Decimal(f"1e-{ndigits}")
        return float(dec.quantize(quantum, rounding=ROUND_HALF_UP))
    factor = Decimal(f"1e{-ndigits}")
    return float((dec / factor).quantize(Decimal("1"), rounding=ROUND_HALF_UP) * factor)


def parse_formula(expression: str, allowed_names: Iterable[str]) -> ast.Expression:
    """Parse and validate a score formula against ``allowed_names``.

    Raises :class:`FormulaError` with a clear message on any disallowed syntax,
    unknown identifier, or bad function signature.
    """
    text = str(expression or "").strip()
    if not text:
        raise FormulaError("Score formula cannot be empty.")
    try:
        tree = ast.parse(text, mode="eval")
    except SyntaxError as error:
        raise FormulaError(f"Invalid score formula syntax: {error.msg}.") from error

    allowed = set(allowed_names)
    _validate_node(tree.body, allowed)
    return tree


def referenced_names(expression: str, allowed_names: Iterable[str]) -> list[str]:
    """Return the unique group identifiers referenced in ``expression``, in order."""
    tree = parse_formula(expression, allowed_names)
    seen: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load):
            if node.id not in ALLOWED_FUNCTIONS and node.id not in seen:
                seen.append(node.id)
    return seen


def _validate_node(node: ast.AST, allowed_names: set[str]) -> None:
    if isinstance(node, ast.Constant):
        if type(node.value) not in (int, float):
            raise FormulaError(
                f"Only numeric constants are allowed in score formulas (got {type(node.value).__name__})."
            )
        return
    if isinstance(node, ast.Name):
        if node.id in ALLOWED_FUNCTIONS:
            raise FormulaError(f"Function '{node.id}' must be called with parentheses.")
        if node.id not in allowed_names:
            known = ", ".join(sorted(allowed_names)) or "(none)"
            raise FormulaError(
                f"Unknown group '{node.id}' in score formula. Declared groups: {known}."
            )
        return
    if isinstance(node, ast.UnaryOp):
        if not isinstance(node.op, _ALLOWED_UNARYOPS):
            raise FormulaError("Only unary '+' and '-' are allowed in score formulas.")
        _validate_node(node.operand, allowed_names)
        return
    if isinstance(node, ast.BinOp):
        if not isinstance(node.op, _ALLOWED_BINOPS):
            raise FormulaError(
                "Only '+', '-', '*', and '/' operators are allowed in score formulas."
            )
        _validate_node(node.left, allowed_names)
        _validate_node(node.right, allowed_names)
        return
    if isinstance(node, ast.Call):
        if not isinstance(node.func, ast.Name) or node.func.id not in ALLOWED_FUNCTIONS:
            name = node.func.id if isinstance(node.func, ast.Name) else type(node.func).__name__
            raise FormulaError(
                f"Function '{name}' is not allowed in score formulas. "
                f"Allowed functions: {', '.join(sorted(ALLOWED_FUNCTIONS))}."
            )
        if node.keywords:
            raise FormulaError(
                f"Keyword arguments are not allowed in '{node.func.id}(...)'."
            )
        fn = node.func.id
        if fn == "abs":
            if len(node.args) != 1:
                raise FormulaError("abs() takes exactly 1 argument.")
            _validate_node(node.args[0], allowed_names)
            return
        if fn == "round":
            if len(node.args) not in (1, 2):
                raise FormulaError("round() takes 1 or 2 arguments.")
            _validate_node(node.args[0], allowed_names)
            if len(node.args) == 2:
                _extract_round_ndigits(node.args[1])
            return
        if fn in ("min", "max"):
            if len(node.args) < 2:
                raise FormulaError(f"{fn}() requires at least 2 arguments.")
            for arg in node.args:
                _validate_node(arg, allowed_names)
            return
    raise FormulaError(
        f"Unsupported expression element '{type(node).__name__}' in score formula."
    )


def _extract_round_ndigits(node: ast.AST) -> int:
    if isinstance(node, ast.Constant) and type(node.value) is int:
        return int(node.value)
    if (
        isinstance(node, ast.UnaryOp)
        and isinstance(node.op, (ast.UAdd, ast.USub))
        and isinstance(node.operand, ast.Constant)
        and type(node.operand.value) is int
    ):
        value = int(node.operand.value)
        return -value if isinstance(node.op, ast.USub) else value
    raise FormulaError("The second argument to round() must be an integer constant.")


def evaluate_scalar(
    expression: str, values: Mapping[str, float | int | None]
) -> float | None:
    """Evaluate ``expression`` for one mapping of group id -> numeric value.

    Returns ``None`` if any referenced group value is ``None``.
    """
    tree = parse_formula(expression, values.keys())
    return _eval_scalar_node(tree.body, values)


def _eval_scalar_node(
    node: ast.AST, values: Mapping[str, float | int | None]
) -> float | None:
    if isinstance(node, ast.Constant):
        return float(node.value)
    if isinstance(node, ast.Name):
        raw = values.get(node.id)
        return None if raw is None else float(raw)
    if isinstance(node, ast.UnaryOp):
        operand = _eval_scalar_node(node.operand, values)
        if operand is None:
            return None
        return -operand if isinstance(node.op, ast.USub) else +operand
    if isinstance(node, ast.BinOp):
        left = _eval_scalar_node(node.left, values)
        right = _eval_scalar_node(node.right, values)
        if left is None or right is None:
            return None
        if isinstance(node.op, ast.Add):
            return left + right
        if isinstance(node.op, ast.Sub):
            return left - right
        if isinstance(node.op, ast.Mult):
            return left * right
        if isinstance(node.op, ast.Div):
            if right == 0:
                raise FormulaError("Division by zero in score formula.")
            return left / right
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
        fn = node.func.id
        if fn == "abs":
            val = _eval_scalar_node(node.args[0], values)
            return None if val is None else abs(val)
        if fn == "round":
            val = _eval_scalar_node(node.args[0], values)
            if val is None:
                return None
            ndigits = _extract_round_ndigits(node.args[1]) if len(node.args) == 2 else 0
            return round_half_away_from_zero(val, ndigits)
        if fn in ("min", "max"):
            args = [_eval_scalar_node(arg, values) for arg in node.args]
            if any(a is None for a in args):
                return None
            return min(args) if fn == "min" else max(args)  # type: ignore[type-var]
    raise FormulaError(f"Cannot evaluate node '{type(node).__name__}'.")


def to_polars_expr(
    expression: str, column_map: Mapping[str, str]
) -> pl.Expr:
    """Compile a validated score formula into a Polars :class:`polars.Expr`.

    ``column_map`` maps each group id to its column name in the DataFrame.
    """
    tree = parse_formula(expression, column_map.keys())
    return _to_polars_node(tree.body, column_map)


def _to_polars_node(node: ast.AST, column_map: Mapping[str, str]) -> pl.Expr:
    if isinstance(node, ast.Constant):
        return pl.lit(float(node.value), dtype=pl.Float64)
    if isinstance(node, ast.Name):
        return pl.col(column_map[node.id]).cast(pl.Float64)
    if isinstance(node, ast.UnaryOp):
        operand = _to_polars_node(node.operand, column_map)
        return -operand if isinstance(node.op, ast.USub) else operand
    if isinstance(node, ast.BinOp):
        left = _to_polars_node(node.left, column_map)
        right = _to_polars_node(node.right, column_map)
        if isinstance(node.op, ast.Add):
            return left + right
        if isinstance(node.op, ast.Sub):
            return left - right
        if isinstance(node.op, ast.Mult):
            return left * right
        if isinstance(node.op, ast.Div):
            return pl.when(right == 0).then(None).otherwise(left / right)
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
        fn = node.func.id
        if fn == "abs":
            return _to_polars_node(node.args[0], column_map).abs()
        if fn == "round":
            inner = _to_polars_node(node.args[0], column_map)
            ndigits = _extract_round_ndigits(node.args[1]) if len(node.args) == 2 else 0
            # Clear IEEE-754 representation dust before half-away-from-zero rounding.
            cleaned = inner.round(12) if ndigits < 12 else inner
            if ndigits >= 0:
                return cleaned.round(ndigits, mode="half_away_from_zero")
            factor = float(10 ** (-ndigits))
            return (cleaned / factor).round(0, mode="half_away_from_zero") * factor
        if fn == "min":
            exprs = [_to_polars_node(arg, column_map) for arg in node.args]
            # Propagate null if any operand is null, matching scalar semantics.
            any_null = pl.any_horizontal([e.is_null() for e in exprs])
            return pl.when(any_null).then(None).otherwise(pl.min_horizontal(exprs))
        if fn == "max":
            exprs = [_to_polars_node(arg, column_map) for arg in node.args]
            any_null = pl.any_horizontal([e.is_null() for e in exprs])
            return pl.when(any_null).then(None).otherwise(pl.max_horizontal(exprs))
    raise FormulaError(f"Cannot compile node '{type(node).__name__}' to Polars.")
