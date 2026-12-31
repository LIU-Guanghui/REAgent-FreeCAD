"""Stateless pure-stdlib AST math calculator for the client tool layer."""

from __future__ import annotations

import ast
import keyword
import math
import operator
from typing import Any, Callable

from REAgent.errors import ProtocolError
from REAgent.tools import ToolSpec

CALC_TOOL_NAME = "cad_calc"
_MAX_SOURCE_CHARS, _MAX_AST_NODES, _MAX_CONTAINER, _MAX_EXPONENT, _MAX_POWER_BITS = 4000, 2000, 1000, 1000, 4096
_CONSTANTS: dict[str, float] = {"pi": math.pi, "tau": math.tau, "e": math.e}
_BUILTIN_NAMES = frozenset({"abs", "round", "min", "max", "sum", "len", "pow"})

CALC_TOOL_SPEC = ToolSpec(
    description=(
        "Stateless math calculator for expressions, trigonometry, geometry, and coordinates. Supports arithmetic, "
        "comparisons, boolean/ternary logic, list/tuple literals with integer indexing, sequential assignments (x = expr), "
        "constants (pi, tau, e), and whitelisted functions (abs, round, min, max, sum, len, pow, sqrt, hypot, sin, cos, "
        "tan, asin, acos, atan, atan2, radians, degrees, floor, ceil, fabs, copysign, fmod, log, log10, exp). "
        "Use ** for power, bare function names (no math. prefix), and one expression or x = expr per item."
    ),
    input_schema={
        "type": "object",
        "properties": {
            "expressions": {"type": "array", "items": {"type": "string"}, "minItems": 1,
                            "description": "Non-empty numeric expressions or simple 'name = expr' assignments."},
            "variables": {"type": "object",
                          "description": "Optional legal variable names mapped to finite numbers or nested numeric lists/tuples."},
            "intent": {"type": "string", "description": "Optional short note describing the calculation."},
        },
        "required": ["expressions"],
        "additionalProperties": False,
    },
)

_COMPARE_OPS = {ast.Eq: operator.eq, ast.NotEq: operator.ne, ast.Lt: operator.lt,
                ast.LtE: operator.le, ast.Gt: operator.gt, ast.GtE: operator.ge}
_BINARY_OPS = {ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul,
               ast.Div: operator.truediv, ast.FloorDiv: operator.floordiv, ast.Mod: operator.mod}
_MATH_FUNCS: dict[str, tuple[Callable[..., Any], int, int | None]] = {
    "sqrt": (math.sqrt, 1, 1), "hypot": (math.hypot, 0, None), "sin": (math.sin, 1, 1),
    "cos": (math.cos, 1, 1), "tan": (math.tan, 1, 1), "asin": (math.asin, 1, 1),
    "acos": (math.acos, 1, 1), "atan": (math.atan, 1, 1), "atan2": (math.atan2, 2, 2),
    "radians": (math.radians, 1, 1), "degrees": (math.degrees, 1, 1), "floor": (math.floor, 1, 1),
    "ceil": (math.ceil, 1, 1), "fabs": (math.fabs, 1, 1), "copysign": (math.copysign, 2, 2),
    "fmod": (math.fmod, 2, 2), "log": (math.log, 1, 2), "log10": (math.log10, 1, 1), "exp": (math.exp, 1, 1),
}
_FUNCTION_NAMES = _BUILTIN_NAMES | frozenset(_MATH_FUNCS)


def _clean(value: Any, code: str, label: str) -> Any:
    kind = type(value)
    if kind in (bool, int) or (kind is float and math.isfinite(value)):
        return value
    if kind is float or kind not in (list, tuple):
        raise ProtocolError(code, f"{label} must be a finite number or numeric list/tuple")
    if len(value) > _MAX_CONTAINER:
        raise ProtocolError("calc_limit_exceeded", f"{label} exceeds {_MAX_CONTAINER} items")
    return [_clean(item, code, f"{label}[{index}]") for index, item in enumerate(value)]


def _number(value: Any) -> Any:
    if type(value) not in (int, float, bool):
        raise ProtocolError("calc_error", f"Expected numeric operand, got '{type(value).__name__}'")
    return value


def _power(base: Any, exponent: Any) -> Any:
    _number(base)
    _number(exponent)
    if abs(exponent) > _MAX_EXPONENT:
        raise ProtocolError("calc_limit_exceeded", f"Exponent magnitude exceeds {_MAX_EXPONENT}")
    if type(base) is int and type(exponent) is int and exponent >= 0 and base not in (-1, 0, 1):
        if abs(base).bit_length() * exponent > _MAX_POWER_BITS:
            return _clean(math.pow(float(base), float(exponent)), "calc_error", "Result")
    return _clean(base ** exponent, "calc_error", "Result")


def _arity(name: str, args: list[Any], low: int, high: int | None) -> None:
    if len(args) < low or (high is not None and len(args) > high):
        expected = f"at least {low}" if high is None else (str(low) if low == high else f"{low}-{high}")
        raise ProtocolError("calc_error", f"{name}() takes {expected} argument(s), got {len(args)}")


def _minmax(name: str, args: list[Any]) -> Any:
    if not args or (len(args) == 1 and (type(args[0]) is not list or not args[0])):
        raise ProtocolError("calc_error", f"{name}() requires a numeric list/tuple or arguments")
    values = args[0] if len(args) == 1 else args
    for value in values:
        _number(value)
    return _clean(min(values) if name == "min" else max(values), "calc_error", "Result")


def _invoke(name: str, args: list[Any]) -> Any:
    if name in _BUILTIN_NAMES:
        if name == "pow":
            _arity(name, args, 2, 2)
            return _power(*args)
        if name in ("min", "max"):
            return _minmax(name, args)
        if name == "abs":
            _arity(name, args, 1, 1)
            return _clean(abs(args[0]), "calc_error", "Result")
        if name == "round":
            _arity(name, args, 1, 2)
            return _clean(round(*args), "calc_error", "Result")
        if name == "sum":
            _arity(name, args, 1, 2)
            if type(args[0]) is not list or any(type(item) not in (int, float, bool) for item in args[0]):
                raise ProtocolError("calc_error", "sum() requires a numeric list/tuple")
            if len(args) == 2:
                _number(args[1])
            return _clean(sum(*args), "calc_error", "Result")
        _arity(name, args, 1, 1)
        if type(args[0]) is not list:
            raise ProtocolError("calc_error", "len() requires a list/tuple")
        return _clean(len(args[0]), "calc_error", "Result")
    func, low, high = _MATH_FUNCS[name]
    _arity(name, args, low, high)
    return _clean(func(*args), "calc_error", "Result")


def _eval(node: ast.AST, variables: dict[str, Any]) -> Any:
    if isinstance(node, ast.Constant):
        if type(node.value) in (bool, int) or (type(node.value) is float and math.isfinite(node.value)):
            return node.value
        raise ProtocolError("calc_error", f"Unsupported literal '{type(node.value).__name__}'")
    if isinstance(node, ast.Name):
        if node.id in variables:
            return variables[node.id]
        if node.id in _CONSTANTS:
            return _CONSTANTS[node.id]
        raise ProtocolError("calc_error", f"Unknown or uncalled name '{node.id}'")
    if isinstance(node, ast.BinOp):
        left, right = _eval(node.left, variables), _eval(node.right, variables)
        if isinstance(node.op, ast.Pow):
            return _power(left, right)
        if type(node.op) not in _BINARY_OPS:
            raise ProtocolError("calc_error", f"Unsupported operator '{type(node.op).__name__}'")
        _number(left)
        _number(right)
        return _clean(_BINARY_OPS[type(node.op)](left, right), "calc_error", "Result")
    if isinstance(node, ast.UnaryOp):
        operand = _eval(node.operand, variables)
        if isinstance(node.op, ast.Not):
            return not bool(operand)
        if isinstance(node.op, (ast.UAdd, ast.USub)):
            return _clean((-1 if isinstance(node.op, ast.USub) else 1) * _number(operand), "calc_error", "Result")
        raise ProtocolError("calc_error", f"Unsupported unary operator '{type(node.op).__name__}'")
    if isinstance(node, ast.BoolOp):
        and_op = isinstance(node.op, ast.And)
        for item in node.values[:-1]:
            value = _eval(item, variables)
            if bool(value) != and_op:
                return value
        return _eval(node.values[-1], variables)
    if isinstance(node, ast.Compare):
        left = _eval(node.left, variables)
        for op, comparator in zip(node.ops, node.comparators):
            func = _COMPARE_OPS.get(type(op))
            if func is None:
                raise ProtocolError("calc_error", f"Unsupported comparison '{type(op).__name__}'")
            right = _eval(comparator, variables)
            if not bool(func(left, right)):
                return False
            left = right
        return True
    if isinstance(node, ast.IfExp):
        return _eval(node.body if bool(_eval(node.test, variables)) else node.orelse, variables)
    if isinstance(node, (ast.List, ast.Tuple)):
        if len(node.elts) > _MAX_CONTAINER:
            raise ProtocolError("calc_limit_exceeded", f"Container length exceeds {_MAX_CONTAINER}")
        return [_eval(item, variables) for item in node.elts]
    if isinstance(node, ast.Subscript):
        value, index = _eval(node.value, variables), _eval(node.slice, variables)
        if type(value) is not list or type(index) not in (int, bool):
            raise ProtocolError("calc_error", "Subscript requires a list/tuple and integer index")
        return value[int(index)]
    if isinstance(node, ast.Call):
        if not isinstance(node.func, ast.Name) or node.func.id not in _FUNCTION_NAMES:
            raise ProtocolError(
                "calc_error",
                f"Unsupported function '{ast.unparse(node.func)}'; call whitelisted functions directly without 'math.' prefix",
            )
        if node.keywords or any(isinstance(arg, ast.Starred) for arg in node.args):
            raise ProtocolError("calc_error", "Keyword and starred arguments are not supported")
        return _invoke(node.func.id, [_eval(arg, variables) for arg in node.args])
    raise ProtocolError("calc_error", f"Unsupported syntax '{type(node).__name__}'")


def _parse(text: str, index: int) -> tuple[ast.Module, ast.AST, str | None]:
    tree = ast.parse(text, mode="exec")
    if len(tree.body) != 1:
        raise ProtocolError("calc_error", f"Expression {index + 1}: expected one expression or assignment")
    statement = tree.body[0]
    if isinstance(statement, ast.Expr):
        return tree, statement.value, None
    if isinstance(statement, ast.Assign) and len(statement.targets) == 1 and isinstance(statement.targets[0], ast.Name):
        name = statement.targets[0].id
        if name in _CONSTANTS or name in _FUNCTION_NAMES:
            raise ProtocolError("calc_error", f"Expression {index + 1}: cannot assign to reserved name '{name}'")
        return tree, statement.value, name
    raise ProtocolError("calc_error", f"Expression {index + 1}: only simple expressions or single-variable assignments")


def evaluate_calc(args: Any) -> dict[str, Any]:
    """Validate and evaluate a stateless cad_calc argument object."""

    try:
        if not isinstance(args, dict):
            raise ProtocolError("invalid_calc", "cad_calc arguments must be an object")
        unexpected = [key for key in args if key not in ("expressions", "variables", "intent")]
        if unexpected:
            raise ProtocolError("invalid_calc", f"Unexpected parameter(s) for cad_calc: {', '.join(map(str, unexpected))}")
        if "expressions" not in args:
            raise ProtocolError("invalid_calc", "Missing required parameter 'expressions' for cad_calc")
        expressions = args["expressions"]
        if not isinstance(expressions, list) or not expressions or any(not isinstance(item, str) for item in expressions):
            raise ProtocolError("invalid_calc", "cad_calc 'expressions' must be a non-empty list of strings")
        if "intent" in args and not isinstance(args["intent"], str):
            raise ProtocolError("invalid_calc", "cad_calc 'intent' must be a string")
        if "variables" in args and not isinstance(args["variables"], dict):
            raise ProtocolError("invalid_calc", "cad_calc 'variables' must be an object")
        total_chars = sum(len(item) for item in expressions)
        if total_chars > _MAX_SOURCE_CHARS:
            raise ProtocolError("calc_limit_exceeded", f"Expression source length {total_chars} exceeds {_MAX_SOURCE_CHARS}")
        variables: dict[str, Any] = {}
        for name, value in (args.get("variables") or {}).items():
            if not (isinstance(name, str) and name.isidentifier() and not keyword.iskeyword(name)):
                raise ProtocolError("invalid_calc", f"Invalid variable name {name!r}")
            if name in _CONSTANTS or name in _FUNCTION_NAMES:
                raise ProtocolError("invalid_calc", f"Variable name '{name}' is reserved")
            variables[name] = _clean(value, "invalid_calc", f"variables[{name}]")
        results: list[Any] = []
        total_nodes = 0
        for index, text in enumerate(expressions):
            tree, value_node, assigned = _parse(text, index)
            total_nodes += sum(1 for _ in ast.walk(tree))
            if total_nodes > _MAX_AST_NODES:
                raise ProtocolError("calc_limit_exceeded", f"Total AST nodes exceed {_MAX_AST_NODES}")
            value = _eval(value_node, variables)
            if assigned is not None:
                variables[assigned] = value
            results.append(value)
        return {"results": results, "variables": variables}
    except (RecursionError, MemoryError):
        raise ProtocolError("calc_limit_exceeded", "cad_calc expression is too complex") from None
    except (SyntaxError, ArithmeticError, ValueError, TypeError, IndexError, KeyError) as exc:
        raise ProtocolError("calc_error", f"cad_calc evaluation error: {exc}") from None
