"""
NEXUS Calculator Tool

One safe arithmetic evaluator shared by the fast path and the agent. No
eval(): expressions are parsed to an AST and only listed operations run.
"""

import ast
import math
import operator
import re
from fractions import Fraction

from tools.response import ToolResponse


MAX_EXPRESSION_CHARS = 300
MAX_EXPONENT = 1000
MAX_MAGNITUDE = 10 ** 100

_SCALES = {"thousand": 10 ** 3, "million": 10 ** 6,
           "billion": 10 ** 9, "trillion": 10 ** 12}

_OPERATORS = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Mult: operator.mul,
    ast.Div: operator.truediv,
    ast.FloorDiv: operator.floordiv,
    ast.Mod: operator.mod,
    ast.Pow: operator.pow,
}

_FUNCTIONS = {"sqrt": math.sqrt, "abs": abs, "round": round,
              "min": min, "max": max}

_NUMBER = r"\d+(?:\.\d+)?"


def normalize_expression(text):
    """Turn common written forms into plain arithmetic."""
    value = str(text or "").lower()
    value = value.replace("\u00d7", "*").replace("\u00f7", "/").replace("^", "**")
    # Thousands separators: 1,250,000 -> 1250000.
    value = re.sub(r"(?<![\d.])\d{1,3}(?:,\d{3})+(?!\d)",
                   lambda m: m.group(0).replace(",", ""), value)

    def scaled(match):
        number = Fraction(match.group(1)) * _SCALES[match.group(2)]
        return str(int(number)) if number.denominator == 1 else str(float(number))

    value = re.sub(rf"({_NUMBER})\s*({'|'.join(_SCALES)})\b", scaled, value)
    value = re.sub(
        rf"({_NUMBER})\s*(?:%|percent\b|per cent\b)\s*of\s*"
        rf"({_NUMBER}(?:\s*\*\*\s*{_NUMBER})?)",
        r"((\1/100)*\2)", value)
    for words, symbol in (
        (r"multiplied by|(?<=\d)\s*x\s*(?=\d)|\btimes\b", "*"),
        (r"\bdivided by\b", "/"),
        (r"\bplus\b", "+"),
        (r"\bminus\b", "-"),
        (r"\bto the power of\b", "**"),
    ):
        value = re.sub(words, f" {symbol} ", value)
    return re.sub(r"\s+", " ", value).strip(" ?=.!")


def _walk(node, number, depth=0):
    """Evaluate an allowed AST; `number` converts literals (float or exact)."""
    if depth > 50:
        raise ValueError("Expression is too deeply nested")
    if isinstance(node, ast.Constant):
        if isinstance(node.value, bool) or not isinstance(node.value, (int, float)):
            raise ValueError("Only numbers are allowed")
        return number(node.value)
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.UAdd, ast.USub)):
        operand = _walk(node.operand, number, depth + 1)
        return -operand if isinstance(node.op, ast.USub) else operand
    if isinstance(node, ast.BinOp) and type(node.op) in _OPERATORS:
        left = _walk(node.left, number, depth + 1)
        right = _walk(node.right, number, depth + 1)
        if isinstance(node.op, ast.Pow) and (
            abs(right) > MAX_EXPONENT
            or (abs(left) > 1 and abs(right) * math.log10(abs(float(left))) > 100)
        ):
            raise ValueError("Exponent is too large")
        result = _OPERATORS[type(node.op)](left, right)
        if isinstance(result, complex) or abs(result) > MAX_MAGNITUDE:
            raise ValueError("Result is out of range")
        return result
    if (isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
            and node.func.id in _FUNCTIONS and not node.keywords):
        args = [_walk(item, number, depth + 1) for item in node.args]
        return _FUNCTIONS[node.func.id](*args)
    raise ValueError("Invalid expression")


def _parse(expression):
    if len(expression) > MAX_EXPRESSION_CHARS:
        raise ValueError("Expression is too long")
    return ast.parse(expression, mode="eval").body


def evaluate(expression):
    result = _walk(_parse(expression), lambda value: value)
    if isinstance(result, float) and not math.isfinite(result):
        raise ValueError("Result is not finite")
    return result


def evaluate_exact(expression):
    """A second evaluation in exact rational arithmetic, used as a check."""
    return _walk(_parse(expression), lambda value: Fraction(str(value)))


def format_number(value):
    if isinstance(value, int):
        return str(value)
    if value == int(value) and abs(value) < 10 ** 15:
        return str(int(value))
    return f"{value:.12g}"


# Words that do not change what an arithmetic request means.
_FILLER = frozenset(
    "a an and answer calculate can compute could equal equals find give hey how "
    "i is it me much need nexus of ok okay out please result solve sum tell "
    "thanks the to u value want what whats work you s".split()
)


def extract_expression(text):
    """The single arithmetic expression in a request, or "" if ambiguous."""
    normalized = normalize_expression(text)
    spans = [
        item.strip(" .")
        for item in re.findall(r"(?:sqrt|abs|round|min|max|[\d\s+\-*/%().,])+", normalized)
        if re.search(r"\d", item)
    ]
    # Every number must belong to one expression; dropping one silently
    # would give a confident wrong answer.
    if len(spans) != 1 or not re.search(r"[+\-*/%]|sqrt|abs|round|min|max", spans[0]):
        return ""
    # A leftover word such as "half", "squared" or "tax" changes the sum.
    rest = normalized.replace(spans[0].strip(" ."), " ", 1)
    if any(word not in _FILLER for word in re.findall(r"[a-z]+", rest)):
        return ""
    return spans[0].strip(" ,")


class AgentCalculatorTool:
    """Read-only arithmetic tool exposed to the registry-driven agent."""

    name = "agent_calculator"
    description = (
        "Performs exact, safe arithmetic. Pass 'expression' using numbers and "
        "+ - * / ** % ( ) sqrt() round(), for example (8/32)*100."
    )
    category = "calculation"
    capabilities = ("calculation",)
    parameters = {
        "type": "object",
        "properties": {
            "expression": {"type": "string", "maxLength": MAX_EXPRESSION_CHARS},
            "query": {"type": "string"},
        },
        "additionalProperties": False,
    }
    metadata = {"read_only": True, "structured": True}

    def can_handle(self, query):
        text = str(query or "").lower()
        has_numbers = len(re.findall(r"\d+(?:\.\d+)?", text)) >= 2
        return has_numbers and (
            any(word in text for word in (
                "calculate", "calculation", "percentage", "percent",
                "work out", "compute", "how much"
            ))
            or bool(re.search(r"\d+(?:\.\d+)?\s*(?:gb|mb|%)?\s+out of\s+\d", text))
        )

    def execute(self, query=None, expression=None):
        text = str(query or "").lower()
        if expression:
            target = normalize_expression(expression)
        else:
            text = re.sub(r"(?<=\d),(?=\d{3}\b)", "", text)
            ratio = re.search(
                rf"({_NUMBER})\s*(?:gb|mb)?\s+(?:is\s+)?out of\s+({_NUMBER})", text)
            if ratio and re.search(r"percentage|percent|per cent|%", text):
                numerator, denominator = ratio.groups()
                target = f"{numerator}/{denominator}*100"
            else:
                target = extract_expression(text)
        if not target:
            return ToolResponse.failure(
                "I couldn't extract a single unambiguous arithmetic expression.")
        try:
            value = evaluate(target)
        except ZeroDivisionError:
            return ToolResponse.failure("Cannot divide by a zero denominator.")
        except Exception:
            return ToolResponse.failure(
                f"I couldn't safely evaluate that arithmetic expression: {target}")
        rendered = format_number(value)
        return ToolResponse.success(
            f"{target} = {rendered}",
            {"expression": target, "value": rendered},
        )

    def verify(self, arguments, response):
        """Recompute in exact arithmetic and compare with the reported value."""
        data = getattr(response, "data", None) or {}
        try:
            exact = float(evaluate_exact(data["expression"]))
            matches = math.isclose(exact, float(data["value"]), rel_tol=1e-9, abs_tol=1e-9)
        except Exception:
            return None
        return {"verified": matches,
                "evidence": "Recomputed with exact rational arithmetic."}


class CalculatorTool:

    name = "calculator"

    def can_handle(self, text):
        if not text:
            return False
        lowered = text.lower()
        return (
            any(word in lowered for word in ("calculate", "what is", "solve"))
            and any(symbol in lowered for symbol in ("+", "-", "*", "/", "%", "^"))
        )

    def execute(self, text):
        try:
            expression = self.extract_expression(text)
            if not expression:
                return None
            return format_number(self.safe_eval(expression))
        except Exception:
            return None

    def extract_expression(self, text):
        text = str(text).lower()
        for lead in ("what is", "what's", "calculate", "solve"):
            text = text.replace(lead, "")
        return normalize_expression(text)

    def safe_eval(self, expression):
        return evaluate(expression)
