"""The subset of JSON Schema a skill's output schema may use.

Pure functions, importing nothing from the workspace, so the ``skills.single``
worker can validate an answer without reaching storage (the worker boundary in
``tests/test_agent_final_boundaries.py``).
"""

from __future__ import annotations

#: The JSON Schema keywords a skill's output schema may use. A small subset,
#: implemented here rather than by a dependency, and refused beyond it: an
#: author who writes a keyword this validator would silently ignore believes
#: the answer is checked for something it is not.
SCHEMA_KEYWORDS = frozenset(
    {
        "type", "properties", "required", "additionalProperties", "items",
        "enum", "minItems", "maxItems", "minLength", "maxLength", "minimum",
        "maximum", "description", "title",
    }
)
_TYPES = ("object", "array", "string", "number", "integer", "boolean", "null")


def _is_int(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _is_number(value: object) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _enum_contains(options: list, value: object) -> bool:
    for item in options:
        if isinstance(item, bool) or isinstance(value, bool):
            if type(item) is type(value) and item == value:
                return True
        elif item == value:
            return True
    return False


def check_schema(schema: object, path: str = "$") -> list[str]:
    """What is wrong with a schema itself, before any answer is checked."""

    if not isinstance(schema, dict):
        return [f"{path} must be an object"]
    problems: list[str] = []
    unknown = sorted(set(schema) - SCHEMA_KEYWORDS)
    if unknown:
        problems.append(f"{path} uses unsupported keyword(s): {', '.join(unknown)}")
    if "type" in schema and schema["type"] is not None:
        types = schema["type"]
        if isinstance(types, list):
            if not types:
                problems.append(f"{path}.type must not be empty")
            for value in types:
                if not isinstance(value, str) or value not in _TYPES:
                    problems.append(f"{path} has unknown type '{value}'")
        elif not isinstance(types, str) or types not in _TYPES:
            problems.append(f"{path} has unknown type '{types}'")
    if "properties" in schema and schema["properties"] is not None:
        if not isinstance(schema["properties"], dict):
            problems.append(f"{path}.properties must be an object")
        else:
            for key, child in schema["properties"].items():
                problems.extend(check_schema(child, f"{path}.{key}"))
    if "additionalProperties" in schema:
        additional = schema["additionalProperties"]
        if isinstance(additional, dict):
            problems.extend(check_schema(additional, f"{path}.*"))
        elif not isinstance(additional, bool):
            problems.append(f"{path}.additionalProperties must be a boolean or a schema object")
    if "items" in schema:
        problems.extend(check_schema(schema["items"], f"{path}[]"))
    required = schema.get("required")
    if required is not None and (
        not isinstance(required, list) or any(not isinstance(item, str) for item in required)
    ):
        problems.append(f"{path}.required must be a list of property names")
    if "enum" in schema:
        if not isinstance(schema["enum"], list) or not schema["enum"]:
            problems.append(f"{path}.enum must be a non-empty list")
    for keyword in ("minLength", "maxLength", "minItems", "maxItems"):
        if keyword in schema and (not _is_int(schema[keyword]) or schema[keyword] < 0):
            problems.append(f"{path}.{keyword} must be a non-negative integer")
    for keyword in ("minimum", "maximum"):
        if keyword in schema and not _is_number(schema[keyword]):
            problems.append(f"{path}.{keyword} must be a number")
    for keyword in ("title", "description"):
        if keyword in schema and schema[keyword] is not None and not isinstance(schema[keyword], str):
            problems.append(f"{path}.{keyword} must be a string")
    return problems


def _type_matches(value: object, expected: str) -> bool:
    if expected == "object":
        return isinstance(value, dict)
    if expected == "array":
        return isinstance(value, list)
    if expected == "string":
        return isinstance(value, str)
    if expected == "integer":
        return _is_int(value)
    if expected == "number":
        return _is_number(value)
    if expected == "boolean":
        return isinstance(value, bool)
    return value is None


def validate_against(value: object, schema: dict, path: str = "$") -> list[str]:
    """Every way ``value`` fails ``schema``, as path-tagged messages.

    Collected rather than stopping at the first, so one repair turn can fix
    them together.
    """

    errors: list[str] = []
    types = schema.get("type")
    allowed = types if isinstance(types, list) else ([types] if types else [])
    if allowed and not any(_type_matches(value, item) for item in allowed):
        return [f"{path} must be {' or '.join(str(item) for item in allowed)}"]
    if "enum" in schema and not _enum_contains(schema["enum"], value):
        errors.append(f"{path} must be one of {schema['enum']}")
    if isinstance(value, str):
        if "minLength" in schema and len(value) < schema["minLength"]:
            errors.append(f"{path} is shorter than {schema['minLength']} characters")
        if "maxLength" in schema and len(value) > schema["maxLength"]:
            errors.append(f"{path} is longer than {schema['maxLength']} characters")
    if _is_number(value):
        if "minimum" in schema and value < schema["minimum"]:
            errors.append(f"{path} is below {schema['minimum']}")
        if "maximum" in schema and value > schema["maximum"]:
            errors.append(f"{path} is above {schema['maximum']}")
    if isinstance(value, dict):
        properties = dict(schema.get("properties") or {})
        for key in schema.get("required") or []:
            if key not in value:
                errors.append(f"{path}.{key} is required")
        additional = schema.get("additionalProperties")
        extra_keys = sorted(set(value) - set(properties))
        if additional is False:
            for key in extra_keys:
                errors.append(f"{path}.{key} is not a declared property")
        elif isinstance(additional, dict):
            for key in extra_keys:
                errors.extend(validate_against(value[key], additional, f"{path}.{key}"))
        for key, child in properties.items():
            if key in value:
                errors.extend(validate_against(value[key], child, f"{path}.{key}"))
    if isinstance(value, list):
        if "minItems" in schema and len(value) < schema["minItems"]:
            errors.append(f"{path} has fewer than {schema['minItems']} items")
        if "maxItems" in schema and len(value) > schema["maxItems"]:
            errors.append(f"{path} has more than {schema['maxItems']} items")
        if isinstance(schema.get("items"), dict):
            for index, item in enumerate(value):
                errors.extend(validate_against(item, schema["items"], f"{path}[{index}]"))
    return errors



__all__ = ["SCHEMA_KEYWORDS", "check_schema", "validate_against"]
