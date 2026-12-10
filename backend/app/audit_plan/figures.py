"""Numbers as a source writes them, for checking a stated figure against it.

Pure on purpose: the ``risk.revised`` worker applies the same rule as
``driver_evidence`` to its context bundle, and a worker may not import anything
that reaches the workspace.
"""

from __future__ import annotations

import re

_NUMBER = re.compile(r"\d[\d,]*(?:\.\d+)?")


def numbers_in(text: str) -> list[float]:
    """Every number written in ``text``, commas between digit groups dropped.

    Compared as numbers, so ``280.5`` matches ``280.50`` and ``1,234`` matches
    ``1234``; a unit or word around a figure is not compared.
    """
    out: list[float] = []
    for match in _NUMBER.finditer(str(text or "")):
        token = match.group(0).rstrip(",").replace(",", "")
        try:
            out.append(float(token))
        except ValueError:
            continue
    return out
