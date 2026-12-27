"""
What a request needs, judged without the model.

These are general signals (fresh facts, arithmetic, PC readings), not
rules for particular prompts. They decide routing and stop the agent from
finishing before a needed kind of work has been attempted.
"""

import re

from tools.media import detect_media
from tools.system_info import detect_topics


# "research" as a command, not as a noun ("open the research folder").
# Plain "search ..." stays with the browser tool.
_EXPLICIT_RESEARCH = re.compile(
    r"(?:^|\b(?:and|then|please|to|nexus|hey|ok|okay)\s+|[,;.]\s*)"
    r"(?:research|investigate|find out (?:about|what|who|when|how))\b"
)
_FRESH = re.compile(
    r"\b(?:current|currently|latest|recent|today'?s?|as of now|right now|"
    r"this (?:week|month|year))\b"
)
# Facts that change over time even when the user does not say "current".
_VOLATILE = re.compile(
    r"\b(?:population of|price of|stock price|share price|exchange rate|"
    r"weather (?:in|for)|news (?:about|on)|latest version|"
    r"who is the (?:president|prime minister|ceo|king|queen|governor|mayor))\b"
)
_ASKING = re.compile(
    r"\b(?:what|what's|who|who's|when|where|which|how many|how much|find|"
    r"tell me|give me|get|show|check|compare|look up)\b"
)
# About the user, NEXUS or this PC: never send these to a web search.
_PERSONAL = re.compile(
    r"\b(?:my|mine|our|i|we|you|your|you're)\b"
    r"|\bon (?:the )?screen\b|\bthis (?:window|folder|file|tab|document)\b"
    r"|\bcurrent (?:window|folder|tab|file|directory|document)\b"
    r"|\b(?:show|check) (?:me )?the (?:battery|cpu|ram|memory usage|disk space|volume|wi-?fi)\b"
)
# Why the user is asking says nothing about what is being asked.
_ASIDE = re.compile(
    r"\bfor (?:my|our) \w+(?: (?:report|project|essay|work|class))?\b"
    r"|\bi(?:'d| would)? (?:want|need|like|am trying)(?: to know)?\b"
    r"|\bi was wondering\b"
)

# "how to ..." names a topic; it does not ask NEXUS to calculate.
_HOW_TO = re.compile(r"\bhow (?:to|do (?:i|you)) .*?(?=$|\b(?:and then|then)\b)")
_COMMAND = re.compile(
    r"(?:^|\b(?:and|then|please)\s+|[,;.]\s*)"
    r"(?:calculate|compute|work out|multiply|divide|subtract)\b"
)
# A lone "/" is not arithmetic: 9/11, 24/7, Windows 10/11.
_ARITHMETIC = re.compile(
    r"\d\s*%|\d\s*(?:\*|\+|\^|\btimes\b)\s*\d|\d\s+/\s+\d"
    r"|\b(?:multiplied|divided) by\b"
)
_MEASURE = re.compile(r"\b(?:percentage|percent|per cent|average|sum|ratio)\b")

_DEPENDS = re.compile(
    r"\b(?:and|then|after that)\b.*\b(?:it|that|this|those|these|them|"
    r"the (?:result|figure|number|total|answer|value))\b|\bcompare\b"
)


def _normal(text):
    text = " ".join(str(text or "").casefold().split())
    # "can you ..." is politeness, not a question about NEXUS.
    return re.sub(r"\b(?:can|could|would|will) (?:you|u)\b(?: please)?", "", text).strip()


def needs_research(text):
    text = _normal(text)
    if not text:
        return False
    if _EXPLICIT_RESEARCH.search(text):
        return True
    about = _ASIDE.sub(" ", text)
    local = re.sub(r"\s*\b(?:right now|as of now|currently)\b", "", about).strip(" ?.!")
    if _PERSONAL.search(about) or detect_topics(local) or detect_media(local):
        return False
    return bool(
        (_FRESH.search(text) or _VOLATILE.search(text)) and _ASKING.search(text)
    )


def needs_calculation(text):
    text = _HOW_TO.sub(" ", _normal(text)).strip()
    return bool(
        _COMMAND.search(text) or _ARITHMETIC.search(text)
        or (_MEASURE.search(text) and re.search(r"\d", text))
    )


def depends_on_result(text):
    return bool(_DEPENDS.search(_normal(text)))


def required_capabilities(text):
    needed = set()
    if needs_research(text):
        needed.add("web_research")
    if needs_calculation(text):
        needed.add("calculation")
    if detect_topics(re.sub(r"\s*\bright now\b", "", _normal(text)).strip(" ?.!")):
        needed.add("system_read")
    return needed
