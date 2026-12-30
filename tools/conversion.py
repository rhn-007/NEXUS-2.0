"""
Plain sums and unit conversions, answered without the model.

solve() returns None unless the whole sentence is understood, so a request
with anything left over goes to the normal paths instead of being half done.
"""

import re

from tools.calculator import evaluate, format_number, normalize_expression

_NUM = r"-?\d+(?:\.\d+)?"

# unit -> (dimension, size in the dimension's base unit, label)
_UNITS = {}


def _unit(dimension, size, label, *names):
    for name in names:
        _UNITS[name] = (dimension, size, label)


_unit("length", 0.001, "mm", "mm", "millimetre", "millimeter")
_unit("length", 0.01, "cm", "cm", "centimetre", "centimeter")
_unit("length", 1.0, "m", "m", "metre", "meter")
_unit("length", 1000.0, "km", "km", "kilometre", "kilometer")
_unit("length", 0.0254, "in", "inch", "inches")
_unit("length", 0.3048, "ft", "ft", "foot", "feet")
_unit("length", 0.9144, "yd", "yd", "yard")
_unit("length", 1609.344, "mi", "mi", "mile")
_unit("mass", 0.000001, "mg", "mg", "milligram")
_unit("mass", 0.001, "g", "g", "gram")
_unit("mass", 1.0, "kg", "kg", "kilo", "kilogram")
_unit("mass", 1000.0, "t", "tonne", "metric ton")
_unit("mass", 0.45359237, "lb", "lb", "lbs", "pound")
_unit("mass", 0.028349523125, "oz", "oz", "ounce")
_unit("volume", 0.001, "ml", "ml", "millilitre", "milliliter")
_unit("volume", 1.0, "L", "l", "litre", "liter")
_unit("volume", 3.785411784, "US gal", "gallon", "gal")
_unit("data", 1.0, "B", "byte")
_unit("data", 1024.0, "KB", "kb", "kilobyte")
_unit("data", 1024.0 ** 2, "MB", "mb", "megabyte")
_unit("data", 1024.0 ** 3, "GB", "gb", "gigabyte")
_unit("data", 1024.0 ** 4, "TB", "tb", "terabyte")
_unit("time", 1.0, "s", "second", "sec")
_unit("time", 60.0, "min", "minute", "min")
_unit("time", 3600.0, "h", "hour", "hr")
_unit("time", 86400.0, "days", "day")
_unit("time", 604800.0, "weeks", "week")
_unit("speed", 1 / 3.6, "km/h", "km/h", "kph", "kmh", "kilometres per hour", "kilometers per hour")
_unit("speed", 0.44704, "mph", "mph", "miles per hour")
_unit("speed", 1.0, "m/s", "m/s", "metres per second", "meters per second")
_unit("temperature", 0, "°C", "c", "celsius", "centigrade", "°c", "degrees c", "degrees celsius")
_unit("temperature", 1, "°F", "f", "fahrenheit", "°f", "degrees f", "degrees fahrenheit")
_unit("temperature", 2, "K", "kelvin")

for _name in list(_UNITS):
    if len(_name) > 2 and not _name.endswith("s"):
        _UNITS.setdefault(_name + "s", _UNITS[_name])

_UNIT = "(" + "|".join(sorted(map(re.escape, _UNITS), key=len, reverse=True)) + ")"
_CONVERT = re.compile(rf"^(?:convert )?({_NUM}) ?{_UNIT} (?:to|into|in) {_UNIT}$")
_HOW_MANY = re.compile(
    rf"^how many {_UNIT} (?:is|are|in|make)(?: there in)? ({_NUM}|a|an|one) ?{_UNIT}$")

_LEAD = re.compile(
    r"^(?:(?:hey|ok|okay|nexus|please|so)[, ]+|(?:can|could|would) (?:you|u) (?:please )?)*"
    r"(?:(?:what(?:'s| is)|how much is|calculate|compute|work out|solve|find|"
    r"tell me|give me)\s+)?")
_PHRASES = (
    (rf"(?:the )?square root of ({_NUM})", r"sqrt(\1)"),
    (rf"({_NUM}) squared", r"(\1)**2"),
    (rf"({_NUM}) cubed", r"(\1)**3"),
    (rf"(?:a )?half (?:of )?({_NUM})", r"(\1)/2"),
    (rf"(?:double|twice) ({_NUM})", r"(\1)*2"),
    (rf"triple ({_NUM})", r"(\1)*3"),
)


def _clean(text):
    value = " ".join(str(text or "").lower().replace("\u2019", "'").split())
    value = re.sub(r"(?<=\d),(?=\d{3}(?!\d))", "", value)
    return value.strip(" ?!.=")


def _convert(text):
    match = _CONVERT.match(text)
    if match:
        amount, source, target = match.groups()
    else:
        match = _HOW_MANY.match(text)
        if not match:
            return None
        target, amount, source = match.groups()
        amount = "1" if amount in ("a", "an", "one") else amount
    first, second = _UNITS[source], _UNITS[target]
    if first[0] != second[0]:
        return None
    number = float(amount)
    if first[0] == "temperature":
        celsius = (number, (number - 32) * 5 / 9, number - 273.15)[int(first[1])]
        result = (celsius, celsius * 9 / 5 + 32, celsius + 273.15)[int(second[1])]
    else:
        result = number * first[1] / second[1]
    shown = f"{result:.10g}" if abs(result) >= 1 else f"{result:.6g}"
    return (f"{amount} {first[2]} = {shown} {second[2]}", shown,
            f"{amount} {first[2]} to {second[2]}", "conversion")


_SCALES = {"thousand": 1e3, "million": 1e6, "billion": 1e9, "trillion": 1e12}


def _sum(text, lead):
    # "half of 3 billion" halves three billion, not three.
    body = re.sub(rf"({_NUM}) ?({'|'.join(_SCALES)})\b",
                  lambda m: f"{float(m.group(1)) * _SCALES[m.group(2)]:.15g}", text)
    worded = False
    for pattern, replacement in _PHRASES:
        body, count = re.subn(pattern, replacement, body)
        worded = worded or bool(count)
    expression = normalize_expression(body)
    if not re.fullmatch(r"(?:sqrt|abs|round|min|max|[\d\s+\-*/%().,])+", expression):
        return None
    if not re.search(r"\d", expression) or not re.search(r"[*+\-/%]|sqrt|round|abs|min|max", expression):
        return None
    # Typed bare, "24/7" and "9/11" are not sums.
    # "ok" or the wake word alone does not ask for a calculation.
    asked = re.search(r"what|how much|calculate|compute|work out|solve", lead)
    if not asked and not worded and not re.search(r"[*+^]|sqrt", expression):
        return None
    try:
        result = format_number(evaluate(expression))
    except ZeroDivisionError:
        return ("Cannot divide by zero.", None, expression, "error")
    except Exception:
        return None
    return (f"{expression} = {result}", result, expression, "calculation")


def solve(text):
    """(message, facts) for a whole sum or conversion, else None."""
    cleaned = _clean(text)
    lead = _LEAD.match(cleaned).group(0).strip()
    body = cleaned[_LEAD.match(cleaned).end():].strip()
    found = _convert(body) or _convert(cleaned) or _sum(body, lead)
    if not found:
        return None
    message, value, expression, kind = found
    facts = [] if value is None else [{
        "kind": kind, "value": value, "amount": float(value),
        "expression": expression,
    }]
    return message, facts
