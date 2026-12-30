"""
What a request needs, judged without the model.

These are general signals (fresh facts, arithmetic, PC readings), not
rules for particular prompts. They decide routing and stop the agent from
finishing before a needed kind of work has been attempted.
"""

import re

from core.intent import natural_math_expression, strip_fillers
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

# How the answer should be presented ("provide your sources", "show your
# working") says nothing about whose facts are being asked for.
_PRESENTATION = re.compile(
    r"\b(?:and |also )*(?:provide|give|include|list|cite|show|share|add|explain)"
    r"(?: me| us)? (?:your |the |a |an |some )?"
    r"(?:calculations?|sources?|references?|citations?|links?|working|work|reasoning|steps)"
    r"(?: and (?:your |the )?(?:sources?|references?|citations?|links?))?\b"
    r"|\bwith (?:your )?(?:sources?|references?|citations?)\b"
)
_WANTS_SOURCES = re.compile(r"\b(?:sources?|references?|citations?)\b")

# "how to ..." names a topic; it does not ask NEXUS to calculate.
_HOW_TO = re.compile(r"\bhow (?:to|do (?:i|you)) .*?(?=$|\b(?:and then|then)\b)")
_COMMAND = re.compile(
    r"(?:^|\b(?:and|then|please)\s+|[,;.]\s*)"
    r"(?:calculate|compute|work out|multiply|divide|subtract)\b"
)
# A lone "/" is not arithmetic: 9/11, 24/7, Windows 10/11.
_ARITHMETIC = re.compile(
    r"\d\s*%|\d\s*(?:\*|\+|\^|\btimes\b)\s*\d|\d\s+/\s+\d"
    r"|\b(?:multiplied|divided) by\b|\bsquare root of \d"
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
    about = _ASIDE.sub(" ", _PRESENTATION.sub(" ", text))
    local = re.sub(r"\s*\b(?:right now|as of now|currently)\b", "", about).strip(" ?.!")
    if _PERSONAL.search(about) or detect_topics(local) or detect_media(local):
        return False
    wants_evidence = _PRESENTATION.search(text) and _WANTS_SOURCES.search(text)
    return bool(
        (_FRESH.search(text) or _VOLATILE.search(text) or wants_evidence)
        and _ASKING.search(text)
    )


def asks_for_current(text):
    text = _normal(text)
    return bool(_FRESH.search(text) or _VOLATILE.search(text))


# Words that carry no subject of their own.
_STOPWORDS = frozenset(
    "a an the of for to in on at by with and or but then also is are was were be "
    "been do does did can could would will should i you me my your we our it its "
    "this that these those them they he she what what's who who's when where "
    "which how many much please find tell give get show check look up about "
    "from as if there here any some".split()
)
_GENERIC = frozenset(
    "current currently latest recent today now price version population rate "
    "news weather stock share exchange release date source sources reference "
    "references explain calculation calculate compute percent percentage number "
    "figure value result one thing information info details research "
    "investigate search".split()
)


def content_words(text):
    words = re.findall(r"[a-z0-9]+(?:'[a-z]+)?", str(text or "").casefold())
    return [word for word in words if word not in _STOPWORDS]


def has_subject(text):
    """False when a request names nothing to look up ("the latest price")."""
    return any(word not in _GENERIC for word in content_words(text))


def echoes_request(question, request):
    """True when a "clarifying question" only hands the request back."""
    asked, wanted = set(content_words(question)), set(content_words(request))
    if len(asked) < 3 or not wanted:
        return False
    shared = len(asked & wanted)
    return shared / len(asked) >= 0.8 and shared / len(wanted) >= 0.6


_CLAUSES = re.compile(r"(?<=[.?!;])\s+|,?\s+(?:and then|and also|and|then|also)\s+")


def calculation_expressions(text):
    """Arithmetic the request spells out in full, ready for the calculator."""
    text = re.sub(r"(?<=\d),(?=\d{3}\b)", "", _normal(text))
    found = []
    for clause in _CLAUSES.split(text):
        cleaned = re.sub(r"^also\s+", "", strip_fillers(clause))
        expression = natural_math_expression(cleaned)
        if expression:
            found.append(expression)
    return found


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


# ----------------------------------------------------------------------
# What earlier material belongs to this request
# ----------------------------------------------------------------------

# Words common to many requests; sharing one does not make two related.
_TASK_WORDS = frozenset(
    "calculate calculation percentage percent total usage used memory cpu ram "
    "disk battery computer laptop system model free check explain result amount "
    "number open please nexus also much tell find get know make use".split()
)
_REFERS_BACK = re.compile(
    r"\b(?:it|its|that|this(?! (?:pc|computer|laptop|machine|week|month|year))|"
    r"those|these|them|they|he|she|his|her|him|there|previous|earlier|again|"
    r"same|above|first one|second one|last one|tell me more|"
    r"you (?:said|found|told))\b|^(?:and|also|what about|how about)\b"
)
_GENERAL_QUESTION = re.compile(
    r"^(?:what (?:is|are) (?:a|an|the)\b|what's (?:a|an)\b|why\b|how (?:does|do)\b|"
    r"explain\b|tell me about\b|who (?:is|was)\b)"
)
_QUESTION = re.compile(
    r"^(?:what|what's|why|how|who|when|where|which|is|are|does|do|did|explain|"
    r"tell me|(?:can|could|would) (?:you|u) (?:help|explain|tell))\b|\?$"
)


def topic_words(text):
    """The words that say what a request is about."""
    return {
        word for word in (w.split("'")[0] for w in content_words(text))
        if len(word) > 2 and not word.isdigit()
        and word not in _GENERIC and word not in _TASK_WORDS
    }


def is_question(text):
    return bool(_QUESTION.search(" ".join(str(text or "").casefold().split())))


def is_general_question(text):
    """A knowledge question that needs no tool and no action planner."""
    lowered = " ".join(str(text or "").casefold().split())
    return bool(_GENERAL_QUESTION.search(lowered)) and not re.search(
        r"\b(?:my|this|on screen|playing|running|open)\b", lowered
    )


def is_local_request(text):
    """Only PC readings and arithmetic: stored research has no place in it."""
    needed = required_capabilities(text)
    if not needed or not needed <= {"system_read", "calculation"}:
        return False
    # "what percent of Japan's population ..." names a subject, not a sum.
    return "system_read" in needed or bool(calculation_expressions(text))


def is_relevant(request, heading, content=""):
    """True when stored material is about the same subject as the request."""
    terms = topic_words(request)
    if not terms or is_local_request(request):
        return False
    words = set(re.findall(r"[a-z0-9]+", str(heading or "").casefold()))
    if terms & words:
        return True
    body = set(re.findall(r"[a-z0-9]+", str(content or "").casefold()))
    return len(terms & body) >= 2


def relevant_history(request, recent):
    """Earlier messages this request actually builds on."""
    recent = [item for item in (recent or []) if isinstance(item, dict)]
    # Only the opening clause can point outside the request itself.
    opening = _CLAUSES.split(_normal(request))[0]
    if _REFERS_BACK.search(opening):
        return recent
    terms = topic_words(request)
    keep = set()
    for index, item in enumerate(recent):
        words = set(re.findall(r"[a-z0-9]+", str(item.get("content", "")).casefold()))
        if terms & words:
            keep.add(index)
            # An answer travels with its question, and the reverse.
            other = index + 1 if item.get("role") == "user" else index - 1
            if 0 <= other < len(recent) and recent[other].get("role") != item.get("role"):
                keep.add(other)
    return [recent[index] for index in sorted(keep)]
