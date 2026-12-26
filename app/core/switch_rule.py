"""The owner-editable "should this slice be redone in OrcaSlicer?" rule (0.49.0, DECISIONS D80).

The rule is a small arithmetic/comparison expression over named numbers, for example
``(purged_amount + tower_amount) > (total_amount * 0.25)``. It is parsed with `ast` and evaluated by this module's own walker: only numbers,
the variable names below, ``+ - * / ** %``, comparisons, ``and`` / ``or`` / ``not`` and ``a if cond else b`` are allowed. No function calls,
attributes, subscripts or strings, so a rule typed into Settings can never run code.
"""
from __future__ import annotations

import ast
import operator
from typing import Any

DEFAULT_RULE = "(purged_amount + tower_amount) > (total_amount * 0.25)"

# name -> what it means (shown in Settings and in the rule's error messages)
VARIABLES: dict[str, str] = {
    "purged_amount": "filament pushed out as purge/flush outside the prime tower (mm of filament)",
    "tower_amount": "filament printed into the prime/wipe tower (mm of filament)",
    "total_amount": "all filament extruded for the plate(s) (mm of filament)",
    "ratio": "(purged_amount + tower_amount) / total_amount, 0 when nothing was extruded",
    "tool_changes": "number of filament changes in the G-code",
    "filaments": "how many filaments the plate(s) used",
    "plates": "how many plates were sliced",
}

_BIN = {ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul, ast.Div: operator.truediv, ast.Pow: operator.pow, ast.Mod: operator.mod}
_CMP = {ast.Gt: operator.gt, ast.GtE: operator.ge, ast.Lt: operator.lt, ast.LtE: operator.le, ast.Eq: operator.eq, ast.NotEq: operator.ne}
MAX_LEN = 400


class RuleError(ValueError):
    """The rule text is not an allowed expression (the message says what is wrong)."""


def _parse(text: str) -> ast.Expression:
    if not isinstance(text, str) or not text.strip():
        raise RuleError("the rule is empty")
    if len(text) > MAX_LEN:
        raise RuleError(f"the rule is longer than {MAX_LEN} characters")
    try:
        return ast.parse(text.strip(), mode="eval")
    except SyntaxError as exc:
        raise RuleError(f"not a valid expression: {exc.msg}") from exc


def _eval(node: ast.AST, env: dict[str, float], depth: int = 0) -> Any:
    if depth > 30:
        raise RuleError("the rule is nested too deeply")
    d = depth + 1
    if isinstance(node, ast.Expression):
        return _eval(node.body, env, d)
    if isinstance(node, ast.Constant):
        if isinstance(node.value, bool) or not isinstance(node.value, (int, float)):
            raise RuleError("only numbers are allowed as constants")
        return node.value
    if isinstance(node, ast.Name):
        if node.id not in env:
            raise RuleError(f"unknown name '{node.id}'. Allowed names: {', '.join(VARIABLES)}")
        return env[node.id]
    if isinstance(node, ast.UnaryOp):
        v = _eval(node.operand, env, d)
        if isinstance(node.op, ast.USub):
            return -v
        if isinstance(node.op, ast.UAdd):
            return +v
        if isinstance(node.op, ast.Not):
            return not v
        raise RuleError("only - + and 'not' are allowed as prefix operators")
    if isinstance(node, ast.BinOp):
        fn = _BIN.get(type(node.op))
        if fn is None:
            raise RuleError(f"operator '{type(node.op).__name__}' is not allowed")
        a, b = _eval(node.left, env, d), _eval(node.right, env, d)
        if isinstance(node.op, ast.Pow) and (abs(b) > 10 or abs(a) > 1e9):
            raise RuleError("that power is too large")
        try:
            return fn(a, b)
        except ZeroDivisionError:
            return 0.0
    if isinstance(node, ast.BoolOp):
        vals = (_eval(v, env, d) for v in node.values)
        return all(vals) if isinstance(node.op, ast.And) else any(vals)
    if isinstance(node, ast.Compare):
        left = _eval(node.left, env, d)
        for op, comp in zip(node.ops, node.comparators):
            fn = _CMP.get(type(op))
            if fn is None:
                raise RuleError(f"comparison '{type(op).__name__}' is not allowed")
            right = _eval(comp, env, d)
            if not fn(left, right):
                return False
            left = right
        return True
    if isinstance(node, ast.IfExp):
        return _eval(node.body if _eval(node.test, env, d) else node.orelse, env, d)
    raise RuleError(f"'{type(node).__name__}' is not allowed in a rule")


def validate(text: str) -> str:
    """Raise RuleError when the text is not an allowed rule; return it stripped otherwise. Evaluates once with zeros to catch what parsing cannot."""
    tree = _parse(text)
    _eval(tree, {k: 0.0 for k in VARIABLES})
    return text.strip()


def measures(purged: float, tower: float, total: float, *, tool_changes: int = 0, filaments: int = 0, plates: int = 0) -> dict[str, float]:
    return {"purged_amount": float(purged), "tower_amount": float(tower), "total_amount": float(total),
            "ratio": (float(purged) + float(tower)) / float(total) if total > 0 else 0.0,
            "tool_changes": float(tool_changes), "filaments": float(filaments), "plates": float(plates)}


def evaluate(text: str, values: dict[str, float]) -> bool:
    """True when the slice should be redone in the other engine. Raises RuleError for a rule that is not allowed."""
    return bool(_eval(_parse(text), values))
