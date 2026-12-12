"""基于 AST 白名单的安全数学表达式求值器（Phase 0，彻底替代 eval()）。

设计原则：
1. 仅解析纯算术与白名单数学函数，绝不调用 eval / exec，杜绝代码注入（RCE）；
2. 防 DoS 护栏：限制表达式长度、AST 节点数、乘方指数上限，防止 `9**9**9` 拖垮 worker；
3. 支持广告投放测算常用函数（round / abs / min / max / pow / sqrt / log / log10 / exp / ceil / floor）。
"""

from __future__ import annotations

import ast
import math
import operator
from typing import Any, Callable


class UnsafeExpressionError(ValueError):
    """表达式包含非法语法、禁止操作或超出安全计算边界。"""


MAX_EXPRESSION_LENGTH = 500
MAX_AST_NODES = 64
MAX_EXPONENT = 1000.0
MAX_RESULT_MAGNITUDE = 1e100

_BINARY_OPS: dict[type[ast.operator], Callable[[float, float], float]] = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Mult: operator.mul,
    ast.Div: operator.truediv,
    ast.FloorDiv: operator.floordiv,
    ast.Mod: operator.mod,
}

_UNARY_OPS: dict[type[ast.unaryop], Callable[[float], float]] = {
    ast.UAdd: operator.pos,
    ast.USub: operator.neg,
}

_SAFE_CONSTANTS: dict[str, float] = {
    "pi": math.pi,
    "e": math.e,
}


def _safe_pow(base: int | float, exp: int | float) -> int | float:
    if abs(exp) > MAX_EXPONENT:
        raise UnsafeExpressionError(f"指数绝对值超过安全上限 {int(MAX_EXPONENT)}")
    if base < 0 and isinstance(exp, float) and not exp.is_integer():
        raise UnsafeExpressionError("负数不支持非整数次幂")
    if base == 0 and exp < 0:
        raise ZeroDivisionError("0 的负次幂未定义")
    # 估算结果量级，避免大整数乘方消耗过多 CPU 与内存
    if abs(base) > 1 and exp > 0:
        if exp * math.log10(abs(base)) > 100:
            raise UnsafeExpressionError("幂运算结果超出安全数值范围")
    result = base**exp
    if isinstance(result, complex):
        raise UnsafeExpressionError("不支持复数运算结果")
    return result


def _safe_round(value: int | float, ndigits: int | float | None = None) -> int | float:
    if ndigits is None:
        return round(value)
    if isinstance(ndigits, float) and not ndigits.is_integer():
        raise UnsafeExpressionError("round 的小数位数必须是整数")
    digits = int(ndigits)
    if abs(digits) > 15:
        raise UnsafeExpressionError("round 的小数位数超出范围 [-15, 15]")
    return round(value, digits)


_SAFE_FUNCTIONS: dict[str, Callable[..., int | float]] = {
    "abs": abs,
    "round": _safe_round,
    "min": min,
    "max": max,
    "pow": _safe_pow,
    "sqrt": math.sqrt,
    "log": math.log,
    "log10": math.log10,
    "exp": math.exp,
    "ceil": math.ceil,
    "floor": math.floor,
}


def _check_finite_number(value: Any) -> int | float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise UnsafeExpressionError(f"不支持的数值类型：{type(value).__name__}")
    if isinstance(value, float) and (math.isnan(value) or math.isinf(value)):
        raise UnsafeExpressionError("计算结果不是有限实数")
    if abs(value) > MAX_RESULT_MAGNITUDE:
        raise UnsafeExpressionError("计算结果超出安全数值范围")
    return value


def _eval_node(node: ast.AST) -> int | float:
    if isinstance(node, ast.Expression):
        return _eval_node(node.body)

    if isinstance(node, ast.Constant):
        if isinstance(node.value, bool) or not isinstance(node.value, (int, float)):
            raise UnsafeExpressionError(f"仅允许数字字面量，不支持 {type(node.value).__name__}")
        return _check_finite_number(node.value)

    if isinstance(node, ast.Name):
        if node.id in _SAFE_CONSTANTS:
            return _SAFE_CONSTANTS[node.id]
        raise UnsafeExpressionError(f"不允许的标识符：{node.id}")

    if isinstance(node, ast.UnaryOp):
        op_fn = _UNARY_OPS.get(type(node.op))
        if op_fn is None:
            raise UnsafeExpressionError(f"不支持的一元运算符：{type(node.op).__name__}")
        return _check_finite_number(op_fn(_eval_node(node.operand)))

    if isinstance(node, ast.BinOp):
        left = _eval_node(node.left)
        right = _eval_node(node.right)
        if isinstance(node.op, ast.Pow):
            return _check_finite_number(_safe_pow(left, right))
        op_fn = _BINARY_OPS.get(type(node.op))
        if op_fn is None:
            raise UnsafeExpressionError(f"不支持的二元运算符：{type(node.op).__name__}")
        return _check_finite_number(op_fn(left, right))

    if isinstance(node, ast.Call):
        if not isinstance(node.func, ast.Name):
            raise UnsafeExpressionError("禁止调用对象属性或动态函数")
        if node.keywords:
            raise UnsafeExpressionError("数学函数不支持关键字参数")
        func_name = node.func.id
        func = _SAFE_FUNCTIONS.get(func_name)
        if func is None:
            raise UnsafeExpressionError(f"不允许调用函数：{func_name}")
        if not node.args or len(node.args) > 16:
            raise UnsafeExpressionError(f"函数 {func_name} 参数数量非法")
        evaluated_args = [_eval_node(arg) for arg in node.args]
        return _check_finite_number(func(*evaluated_args))

    raise UnsafeExpressionError(f"不允许的表达式语法：{type(node).__name__}")


def safe_eval_math(expression: str) -> int | float:
    """安全求值数学表达式，返回 int 或 float；非法输入抛 UnsafeExpressionError / ArithmeticError。"""
    if not isinstance(expression, str):
        raise UnsafeExpressionError("expression 必须是字符串")
    stripped = expression.strip()
    if not stripped:
        raise UnsafeExpressionError("表达式不能为空")
    if len(stripped) > MAX_EXPRESSION_LENGTH:
        raise UnsafeExpressionError(f"表达式长度超过上限 {MAX_EXPRESSION_LENGTH} 字符")

    try:
        tree = ast.parse(stripped, mode="eval")
    except SyntaxError as exc:
        raise UnsafeExpressionError(f"表达式语法错误：{exc.msg}") from exc

    node_count = sum(1 for _ in ast.walk(tree))
    if node_count > MAX_AST_NODES:
        raise UnsafeExpressionError(f"表达式过于复杂（节点数 {node_count} > {MAX_AST_NODES}）")

    return _eval_node(tree)
