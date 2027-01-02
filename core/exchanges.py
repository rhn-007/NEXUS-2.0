"""
What was asked and found earlier in this session, so a follow-up can use it.

Each exchange keeps the structured results tools returned (figure, period,
source). References such as "that figure", "my first question" or "what
about China" are resolved here without the model; nothing is guessed, and a
reference that cannot be pinned to one number gets a short question back.

Held in memory for the session. The full transcript is still stored by
ConversationManager.
"""

import re
from dataclasses import dataclass, field

from core.requirements import content_words, topic_words
from tools.calculator import evaluate, format_number
from tools.media import detect_media
from tools.meet import mentions_meeting
from tools.system_info import detect_topics

MAX_EXCHANGES = 100

_ORDINALS = {"first": 0, "second": 1, "third": 2}
_NTH = (r"\b(first|second|third) (?:question|answer|request|figure|number|result|"
        r"value|one|topic|subject|thing|total|population|discussion)\b")
_YEAR = r"(?:19|20)\d\d"
# How a question can be about a measure without using its name.
_SAME_MEASURE = {
    "population": (r"population(?! (?:density|growth))|how many people|"
                   r"inhabitants|residents"),
    "price": r"price|cost|how much", "cost": r"price|cost|how much",
}
# Nouns that name a kind of value without naming a subject.
_MEASURES = ("population", "price", "rate", "version", "cost", "salary", "distance")
_NUMBER = r"\d+(?:,\d{3})*(?:\.\d+)?"

# Something that points at an earlier value.
_REF = (
    r"(?P<ref>that|it|this|"
    r"(?:the |that |your |my )?(?:(?:previous|last|first|second|third|earlier) )?"
    r"(?:[a-z'-]+ ){0,2}?(?:figure|number|result|answer|value|total|population)"
    r"(?: (?:you (?:found|gave(?: me)?|calculated|got)|"
    r"(?:from|to) (?:my |the )?(?:first|second|third|last|previous|earlier) "
    r"(?:question|answer|request)))?)"
)

# (pattern, expression); {x} is the earlier value, {n} a number in the request.
_OPERATIONS = [
    (rf"(?P<n>{_NUMBER})\s*(?:%|percent|per cent) of {_REF}", "{x}*{n}/100"),
    (rf"(?:double|twice) {_REF}", "{x}*2"),
    (rf"triple {_REF}", "{x}*3"),
    (rf"(?:a )?half (?:of )?{_REF}", "{x}/2"),
    (rf"(?:a )?quarter of {_REF}", "{x}/4"),
    (rf"(?:the )?square root of {_REF}", "sqrt({x})"),
    (rf"{_REF} squared", "{x}**2"),
    (rf"add (?P<n>{_NUMBER}) to {_REF}", "{x}+{n}"),
    (rf"subtract (?P<n>{_NUMBER}) from {_REF}", "{x}-{n}"),
    (rf"multiply {_REF} by (?P<n>{_NUMBER})", "{x}*{n}"),
    (rf"divide {_REF} by (?P<n>{_NUMBER})", "{x}/{n}"),
    (rf"{_REF} (?:times|multiplied by) (?P<n>{_NUMBER})", "{x}*{n}"),
    (rf"{_REF} divided by (?P<n>{_NUMBER})", "{x}/{n}"),
    (rf"{_REF} plus (?P<n>{_NUMBER})", "{x}+{n}"),
    (rf"{_REF} minus (?P<n>{_NUMBER})", "{x}-{n}"),
]
_LEAD = (r"(?:(?:ok|okay|and|now|then|so|nexus|please|can you|could you)[, ]+)*"
         r"(?:(?:what(?:'s| is)|calculate|compute|work out|give me|tell me)[, ]+)?")
_ARITHMETIC = [(re.compile(rf"^{_LEAD}{pattern}(?: please)?$"), expression)
               for pattern, expression in _OPERATIONS]

_TAIL = re.compile(
    r"(?:[\s.?!,]*(?:and |also |please )*(?:explain|show|provide|give|include|cite)"
    r"(?: me)?(?: the| your)? (?:calculation|working|result|sources?|references?)"
    r"(?: and (?:your |the )?(?:sources?|calculation))?)*[\s.?!]*$")


_MONTH = (r"(?:january|february|march|april|may|june|july|august|september|"
          r"october|november|december)")
# Numbers that label something rather than measure it.
_NOT_A_VALUE = re.compile(
    rf"https?://\S+|\[\d+\]|\b\d{{4}}-\d\d-\d\d\b"
    rf"|\b(?:\d{{1,2}} )?{_MONTH} (?:\d{{1,2}}, )?\d{{4}}\b|\b{_MONTH} \d{{1,2}}\b"
    r"|\b(?:sources? extracted|new knowledge entries saved|source)\s*:?\s*\d+"
    r"|^\s*\d+[.)]\s", re.IGNORECASE | re.MULTILINE)
_SCALE_WORDS = {"thousand": 1e3, "million": 1e6, "billion": 1e9, "trillion": 1e12}


def answer_numbers(answer, large=False):
    """
    The quantities a written answer states. Years, dates, citation marks and
    counts of sources are left out; for a `large` measure, so are numbers
    under 100 when a figure in the thousands is there.
    """
    found = []
    for money, digits, scale in re.findall(
            rf"(?<![\w./:-])([$\u20ac\u00a3]?)({_NUMBER})(?![\w/:-])"
            rf"(?:\s*({'|'.join(_SCALE_WORDS)})\b)?",
            _NOT_A_VALUE.sub(" ", answer), re.IGNORECASE):
        value = digits.replace(",", "")
        if not scale and not money and re.fullmatch(_YEAR, digits):
            continue
        if scale:
            value = f"{float(value) * _SCALE_WORDS[scale.lower()]:.15g}"
        if value not in found:
            found.append(value)
    if large and any(float(value) >= 1000 for value in found):
        found = [value for value in found if float(value) >= 100]
    return found


def arithmetic_on_result(request):
    """
    Split "look up X and <sum> it" into (lookup, expression template, number).
    Template is "" unless the request is exactly that and nothing more.
    """
    text = _clean(request)
    parts = re.split(r",?\s+(?:and then|and|then)\s+(?=(?:calculate|compute|work out|"
                     r"what|double|triple|half|a half|a quarter|add|subtract|multiply|"
                     r"divide|take|the square))", text, maxsplit=1)
    if len(parts) != 2:
        return "", "", ""
    lookup, rest = parts
    rest = _TAIL.sub("", rest)
    for pattern, template in _ARITHMETIC:
        match = pattern.match(rest)
        if match:
            number = (match.groupdict().get("n") or "").replace(",", "")
            return lookup, template, number
    return "", "", ""


_WHICH = r"(?P<which>first|second|third|last|previous|earlier)"
_THING = r"(?:question|request|thing|topic|subject)"
_SAID = (r"(?: (?:i asked(?: you)?(?: about)?|we (?:discussed|talked about|covered)|"
         r"you (?:explained|told me about)))?")
_LEAD_IN = r"(?:(?:and|so|ok|okay|nexus)[, ]+)*(?:(?:can|could) you (?:tell me|remind me) )?"
# "what was the first thing I asked you", "what did we talk about first"
_ASKED = re.compile(
    rf"^{_LEAD_IN}(?:(?:what (?:was|is)|remind me (?:of|what was))(?: my| the)? "
    rf"{_WHICH}(?: {_THING})?{_SAID}"
    rf"|what did (?:i|we) (?:talk about|discuss) first"
    rf"|what did i (?:first |last )?ask(?: you)?(?: about)?"
    rf"(?: (?P<tail>first|last|before that|just now))?"
    rf"|what (?:was|is) the {_THING} (?:you just explained|i just asked(?: about)?|"
    rf"we were (?:just )?(?:discussing|talking about))"
    rf"|what (?:topic |thing )?did you just explain"
    rf"|what were we (?:just )?(?:talking about|discussing))$"
)
_GO_BACK = re.compile(
    rf"^{_LEAD_IN}(?:(?:please|can you|could you|let's|lets) )?"
    rf"(?:(?:go|get|come) back to|return to) (?P<what>.*\b(?:question|topic|subject|"
    rf"discussion|we (?:discussed|talked about))\b.*)$"
)
_SAID_ABOUT = re.compile(
    rf"^{_LEAD_IN}what did (?:you|we) say about (?P<what>.+?)"
    rf"(?: (?:earlier|before|previously))?$"
)
# Meaning is left to the model; it is only given the exchange being pointed at.
_THAT_ONE = re.compile(
    r"\b(?:what about|tell me more about|more (?:on|about)|explain|expand on|back to)"
    r" the (?P<which>first|second|third) one\b"
)
_MY_EXCHANGE = re.compile(
    r"\bmy (?:first|second|third|previous|last|earlier) (?:question|request)\b")

_RECALL = re.compile(
    r"^(?:(?:and|so|ok|okay)[, ]+)?(?:what (?:was|is|were)|what's|remind me(?: of)?|"
    r"tell me(?: again)?|repeat|give me(?: again)?)\s+(?P<what>.*?\b"
    r"(?:figure|number|result|answer|value|population|calculation|source)\b.*)$"
    r"|^what (?P<what2>.*?\b(?:figure|number|result|answer|population|source)\b"
    r".*?\b(?:did you (?:find|give|get|calculate|use)|was (?:that|it))\b.*)$"
)
# Without one of these, "what is the answer" is an ordinary question.
_ANCHOR = re.compile(
    r"\b(?:(?:first|second|third|previous|last|earlier|that) (?:[a-z'-]+ )?"
    r"(?:figure|number|result|answer|value|calculation|source|question|request)\b|"
    r"you (?:found|gave|got|calculated|used|said)\b|did you\b|"
    r"my (?:\w+ )?question\b)|\b(?:was|is) (?:that|it)$"
)
# "the last result of the election" is about the world, not this session.
_OF_SOMETHING = re.compile(
    r"\b(?:figure|number|result|answer|value|population|source) of (?!my\b|that\b)")
_SOURCE = re.compile(
    r"^(?:(?:and|so)[, ]+)?(?:what (?:was )?(?:your|the) source(?: for (?:that|it))?|"
    r"what source (?:was that|did you use)|where did (?:you get (?:that|it)|that come from)|"
    r"(?:can you )?(?:cite|show)(?: me)? (?:your|the) source|"
    r"when (?:was|is) (?:that|it|that figure|that number|the figure)(?: from| dated)?|"
    r"how (?:old|recent) is (?:that|it)(?: figure| data| number)?)$"
)
_SWAP = re.compile(
    r"^(?:no[, ]+)?(?:(?:sorry[, ]+)?i meant|what about|how about|and (?:what |how )?about|"
    r"and for)\s+(?P<new>(?:the )?[a-z][\w .'-]{1,40}?)(?: instead)?$", re.IGNORECASE)
_SUBJECT = re.compile(
    r"\b(?:of|in|for) (?P<old>(?:the )?[A-Za-z][\w'-]*(?: [A-Za-z][\w'-]*){0,3}?)"
    r"(?=[?.!,]|\s+(?:and|then|today|now|currently|right now)\b|$)")
# Words that show "what about ..." is not naming another subject to look up.
_NOT_ANOTHER = frozenset(
    "open close play start launch stop type send music song video its it my your "
    "some a an lunch dinner breakfast gdp area economy capital size currency "
    "language climate weather spotify chrome me you us tomorrow today tonight "
    "yesterday now later".split())
_NOT_A_SUBJECT = re.compile(
    r"^(?:it|that|this|them|those|me|you|my|your|the (?:other|same|first|last))\b",
    re.IGNORECASE)


# Which discussion is which. A "discussion" is a subject and what follows from
# it; it may be left and resumed ("robotics", something else, "soft robotics").
# Words that frame a request or point at the conversation, not at a subject.
_FRAMING = frozenset(
    "tell explain find give show say know talk talked discuss discussed mean "
    "something anything interesting another example examples more less detail "
    "details further about difference between thing things work works topic "
    "subject question discussion conversation original first second third last "
    "previous earlier before after again back also really please nexus ok okay "
    "why how fact facts use used uses good best one ones mine thanks thank yes no "
    "latest current recent recently today".split())
# "it", "that", "more", "another": the request leans on what came before.
_LEANS_BACK = re.compile(
    r"\b(?:it|its|that|this|those|these|them|they|more|another|further)\b|"
    r"^(?:and |so )?(?:why|how|how so|go on|continue|elaborate)\b")
_ABOUT = re.compile(r"\babout (?P<label>[^?.!,]{2,60})[?.!]*$", re.IGNORECASE)

_STARTING = r"(?:original|initial|starting|opening)"
_TALK = r"(?:discussion|conversation|topic|subject)"
# "what was the original topic", "how did this discussion start"
_ORIGIN = re.compile(
    rf"^{_LEAD_IN}(?:(?:what (?:was|is)|remind me (?:of|what was)) "
    rf"(?:the|our|that) {_STARTING} (?:topic|subject|question)"
    rf"(?: (?:of|in) (?:the|this|our) {_TALK})?"
    rf"|(?:what|how) did (?:this|that|the|our) {_TALK} "
    rf"(?:start|begin)(?: (?:with|as|about))?"
    rf"|what did (?:we|this {_TALK}) (?:start|begin) (?:with|talking about))$"
)
# "what were we discussing before artificial intelligence"
_BEFORE = re.compile(
    rf"^{_LEAD_IN}what (?:(?:were|was) (?:we|i) (?:talking about|discussing|asking about)|"
    rf"did (?:we|i) (?:talk about|discuss|ask about)|"
    rf"(?:was|is) the (?:topic|subject|discussion)) "
    rf"(?:just )?before (?:(?:we|i) (?:talked about|discussed|got to|asked about) )?"
    rf"(?P<what>.+)$"
)
# Asks about the conversation in words none of the above can settle.
_UNSURE = re.compile(
    rf"^{_LEAD_IN}(?:what|which) (?:was|is) (?:the|that|our) (?:[a-z]+ )?"
    rf"(?:topic|subject|discussion)(?: again| we .*)?$"
)


def subject_words(text):
    """What a question names, in order, without the wording around it."""
    words = (word.split("'")[0] for word in content_words(text))
    return [word for word in words
            if len(word) > 1 and not word.isdigit() and word not in _FRAMING]


def _label(question):
    match = _ABOUT.search(question)
    if match and subject_words(match.group("label")):
        return match.group("label").strip()
    return ""


def _is_action(question):
    """Opening, playing and PC readings are not subjects of discussion."""
    text = _clean(question)
    return bool(
        re.match(r"(?:(?:please|can you|could you) )?(?:open|close|play|pause|"
                 r"start|stop|launch|turn|set|mute|unmute|take a)\b", text)
        or (re.search(r"\b(?:my|this) (?:pc|computer|laptop)\b|\bmy (?:battery|disk)\b",
                      text))
        or mentions_meeting(text))


def _is_meta(question):
    """A question about this conversation rather than part of it."""
    text = _clean(question)
    return bool(
        _ASKED.match(text) or _GO_BACK.match(text) or _SAID_ABOUT.match(text)
        or _ORIGIN.match(text) or _BEFORE.match(text) or _UNSURE.match(text)
        or _THAT_ONE.search(text)
        or (_RECALL.match(text) and _ANCHOR.search(text)
            and not _OF_SOMETHING.search(text)))


def _clean(text):
    return " ".join(str(text or "").lower().replace("\u2019", "'").split()).strip(" ?.!")


@dataclass
class Exchange:
    number: int
    question: str
    answer: str
    facts: list = field(default_factory=list)
    discussion: int = 0      # 0: about the conversation, or a command

    def fact(self, prefer=("calculation", "conversion", "figure")):
        for kind in prefer:
            for item in reversed(self.facts):
                if item.get("kind") == kind:
                    return item
        return None


def facts_from(data):
    """The reusable results in one tool's structured data."""
    if not isinstance(data, dict):
        return []
    if data.get("facts"):
        return list(data["facts"])
    found = data.get("findings") or []
    if found:
        first = found[0]
        source = next(
            (item for item in data.get("sources", [])
             if isinstance(item, dict) and item.get("url") == first.get("url")), {})
        return [{
            "kind": first.get("kind"), "value": first.get("value"),
            "amount": first.get("amount"),
            "period": first.get("period") or first.get("date") or "",
            "basis": first.get("basis", ""), "official": bool(first.get("official")),
            "url": first.get("url", ""), "title": source.get("title", ""),
            "published_at": source.get("published_at", ""),
            "retrieved_at": data.get("retrieved_at", ""),
        }]
    facts = []
    if data.get("sources"):
        source = data["sources"][0]
        facts.append({
            "kind": "research", "url": source.get("url", ""),
            "title": source.get("title", ""),
            "published_at": source.get("published_at", ""),
            "retrieved_at": data.get("retrieved_at", ""),
        })
    if data.get("expression") and data.get("value") is not None:
        try:
            amount = float(data["value"])
        except (TypeError, ValueError):
            return facts
        facts.append({"kind": "calculation", "value": str(data["value"]),
                      "amount": amount, "expression": data["expression"]})
    return facts


@dataclass
class Resolution:
    reply: str = ""          # answered here, no tool or model needed
    rewritten: str = ""      # a follow-up spelled out in full, to route normally
    note: str = ""           # an older exchange the model should see
    facts: list = field(default_factory=list)


class ExchangeLog:

    def __init__(self):
        self.items = []
        self.count = 0
        # The discussion a follow-up continues.
        self.active = 0

    def record(self, question, answer, facts=()):
        if not str(question or "").strip() or not str(answer or "").strip():
            return
        self.count += 1
        item = Exchange(
            self.count, str(question).strip(), str(answer).strip(), list(facts))
        item.discussion = self._discussion_for(item)
        self.active = item.discussion or self.active
        self.items.append(item)
        # The first three stay: they are asked for by their place.
        if len(self.items) > MAX_EXCHANGES:
            keep = self._asked_items()[:3]
            del self.items[next(
                index for index, item in enumerate(self.items) if item not in keep)]

    # ------------------------------------------------------------------

    def _discussion_for(self, item):
        if _is_meta(item.question) or _is_action(item.question):
            return 0
        words = subject_words(item.question)
        # A shared word counts when it is what one of the two is mainly about
        # ("robotics" / "soft robotics"), not a shared adjective.
        for earlier in reversed(self.items):
            other = subject_words(earlier.question) if earlier.discussion else []
            if words and other and (words[-1] in other or other[-1] in words):
                return earlier.discussion
        if self.active and (not words or (
                len(words) <= 2 and _LEANS_BACK.search(_clean(item.question)))):
            return self.active
        return item.number

    def _in_discussion(self, discussion):
        return [item for item in self.items if item.discussion == discussion]

    def _topics(self):
        """One opening question per discussion, oldest first."""
        seen = {}
        for item in self.items:
            if item.discussion:
                seen.setdefault(item.discussion, item.question)
        return list(seen.values())

    def resolve(self, text):
        cleaned = _clean(text)
        if not cleaned:
            return Resolution()
        if not self.items:
            # Say so, rather than let the model invent an earlier exchange.
            if _ASKED.match(cleaned) or (
                    re.match(r"(?:(?:and|so)[, ]+)?(?:what|remind me|repeat)\b", cleaned)
                    and _MY_EXCHANGE.search(cleaned)):
                return Resolution(reply=(
                    "You haven't asked me anything earlier in this session."))
            return Resolution()
        return (self._arithmetic(cleaned) or self._origin(cleaned)
                or self._before(cleaned) or self._asked(cleaned)
                or self._go_back(cleaned) or self._said_about(cleaned)
                or self._source(cleaned) or self._recall(cleaned)
                or self._swap(text) or self._that_one(cleaned)
                or self._older(cleaned) or self._unsure(cleaned)
                or self._follow_up(cleaned) or Resolution())

    def select(self, phrase, need=None):
        """The exchange a phrase points at, or None when it is not clear."""
        phrase = _clean(phrase)
        usable = [item for item in self.items if need is None or need(item)]
        ordinal = re.search(_NTH, phrase)
        if ordinal:
            item = self._numbered(_ORDINALS[ordinal.group(1)] + 1)
            if item is None:
                return None
            return item if need is None or need(item) else None
        subject = topic_words(phrase) - {
            "figure", "value", "answer", "question", "request", "previous",
            "earlier", "last", "found", "gave", "got", "calculated", "used",
            "calculation", "source", "did", "said", "give", "again", "repeat",
        }
        # "the population figure": the subject word names which exchange.
        if subject:
            for item in reversed(usable):
                words = set(content_words(item.question)) | set(content_words(item.answer[:200]))
                if subject <= {word.split("'")[0] for word in words}:
                    return item
            return None
        # "the population figure" is a looked-up one, not a later sum.
        if re.search(r"\b(?:population|figure)\b", phrase):
            for item in reversed(usable):
                if any(fact.get("kind") == "figure" for fact in item.facts):
                    return item
        if phrase in ("that", "it", "this"):
            last = self.items[-1]
            return last if need is None or need(last) else None
        return usable[-1] if usable else None

    def _asked_items(self):
        return [item for item in self.items if not _is_meta(item.question)]

    def _numbered(self, number):
        asked = self._asked_items()
        return asked[number - 1] if 0 < number <= len(asked) else None

    @staticmethod
    def _has_number(item):
        fact = item.fact()
        return bool(fact and fact.get("amount") is not None)

    def _arithmetic(self, text):
        for pattern, expression in _ARITHMETIC:
            match = pattern.match(text)
            if not match:
                continue
            ref = match.group("ref")
            item = self.select(ref, self._has_number)
            number = (match.groupdict().get("n") or "").replace(",", "")
            if item is None:
                # A named exchange is read itself, never swapped for the last.
                named = (re.search(_NTH, ref)
                         or topic_words(ref) - {"previous", "earlier", "last", "found",
                                                "gave", "got", "calculated"})
                source = self.select(ref) if named else self.items[-1]
                measure = next((w for w in _MEASURES if w in ref), "")
                if measure and not named:
                    # "that population" is the population asked about, however
                    # many other questions came after it.
                    source = self._latest_about(measure) or source
                if source is None:
                    return Resolution(reply=(
                        f"I don't have a number for \"{ref}\". Which one do you mean?"))
                return self._one_number(source, ref, expression, number)
            measure = next((w for w in _MEASURES if w in ref), "")
            if (measure and not re.search(_NTH, ref)
                    and not topic_words(ref) - {"previous", "earlier", "last", "found",
                                                "gave", "got", "calculated"}):
                # A later question about it may have no stored result.
                later = self._latest_about(measure)
                if later and later.number > item.number and not later.fact():
                    return self._one_number(later, ref, expression, number)
            # "the population figure" means the looked-up one, not a later sum.
            prefer = (("figure", "calculation", "conversion")
                      if re.search(r"population|figure", ref)
                      else ("calculation", "conversion", "figure"))
            fact = item.fact(prefer)
            return self._calculate(
                expression, format_number(fact["amount"]), number, item, fact)
        return None

    def _one_number(self, item, ref, expression, number):
        """An answer without structured results: use it only if unambiguous."""
        values = answer_numbers(item.answer, bool(
            re.search(r"population|price|cost|salary", ref)))
        if len(values) == 1:
            return self._calculate(expression, values[0], number, item, None)
        if values:
            return Resolution(reply=(
                "Which number do you mean? My last answer had "
                + ", ".join(values[:6]) + "."))
        return Resolution(reply=f"I don't have a number for \"{ref}\". Which one do you mean?")

    def _calculate(self, template, value, number, item, fact):
        shown = str(value)
        expression = template.format(
            x=f"({shown})" if shown.startswith("-") else shown, n=number)
        try:
            result = format_number(evaluate(expression))
        except ZeroDivisionError:
            return Resolution(reply="Cannot divide by zero.")
        except Exception:
            return Resolution(reply=f"I couldn't safely calculate {expression}.")
        lines = [f"{expression} = {result}",
                 f"Using {value} from \"{item.question[:120]}\"."]
        facts = [{"kind": "calculation", "value": result,
                  "amount": float(result), "expression": expression}]
        if fact and fact.get("url"):
            lines.append(self._provenance(fact))
            facts.insert(0, fact)
        return Resolution(reply="\n".join(lines), facts=facts)

    @staticmethod
    def _provenance(fact):
        kind = "official source" if fact.get("official") else "secondary source"
        parts = [f"Source ({kind}): {fact.get('title') or fact.get('url')} {fact.get('url', '')}"]
        parts.append(f"Reference period: {fact.get('period') or 'not stated by the source'}.")
        if fact.get("retrieved_at"):
            parts.append(f"Retrieved {fact['retrieved_at']}; not independently verified.")
        return " ".join(parts)

    def _latest_about(self, word):
        pattern = _SAME_MEASURE.get(word, word)
        return next((
            item for item in reversed(self._asked_items())
            if re.search(pattern, item.question, re.IGNORECASE)
            # A sum on an earlier figure is not another source of it.
            and not any(p.match(_clean(item.question)) for p, _ in _ARITHMETIC)), None)

    def _about(self, phrase):
        """Exchanges whose question (or else answer) is about these words."""
        # Every content word counts here: "RAM" is a subject when asked about.
        wanted = {w.split("'")[0] for w in content_words(phrase)} - {
            "question", "topic", "subject", "discussion", "discussed", "talked",
            "earlier", "previous", "back", "first", "second", "third", "last", "one"}
        if not wanted:
            return [], wanted
        for text_of in (lambda item: item.question, lambda item: item.answer):
            found = [item for item in self._asked_items()
                     if wanted <= {w.split("'")[0] for w in content_words(text_of(item))}]
            if found:
                return found, wanted
        return [], wanted

    def _asked(self, text):
        match = _ASKED.match(text)
        if not match:
            return None
        tail = match.group("tail") or ""
        which = match.group("which") or ("first" if tail == "first" else "last")
        if "did i first ask" in text or re.search(r"(?:talk about|discuss) first$", text):
            which = "first"
        asked = self._asked_items()
        if not asked:
            return Resolution(reply=(
                "You haven't asked me anything earlier in this session."))
        if which in _ORDINALS:
            item = self._numbered(_ORDINALS[which] + 1)
            if item is None:
                return Resolution(reply=(
                    f"There is no {which} question yet; you have asked "
                    f"{len(asked)} so far."))
        elif tail == "before that" and len(asked) > 1:
            item = asked[-2]
        else:
            item = asked[-1]
        return Resolution(reply=f"You asked: \"{item.question}\"", facts=item.facts)

    def _origin(self, text):
        if not _ORIGIN.match(text):
            return None
        members = self._in_discussion(self.active)
        if not members:
            return Resolution(reply="We haven't started a topic yet in this session.")
        first = members[0]
        label = _label(first.question)
        reply = (f"This discussion started with {label}. You asked: \"{first.question}\""
                 if label else
                 f"This discussion started when you asked: \"{first.question}\"")
        latest = next((found for found in (_label(item.question) for item in reversed(members))
                       if found), "")
        if latest and latest.casefold() != label.casefold():
            reply += f"\nIt most recently moved to {latest}."
        return Resolution(reply=reply, facts=first.facts)

    def _before(self, text):
        match = _BEFORE.match(text)
        if not match or match.group("what") in ("that", "this", "it"):
            return None
        found, wanted = self._about(match.group("what"))
        if not found:
            # Perhaps a question about history; only claim it if it says "we".
            return Resolution(reply=(
                "I don't have an earlier question about that in this session.")
            ) if wanted and re.search(r"\b(?:we|i)\b", text) else None
        asked = self._asked_items()
        index = asked.index(found[-1])
        while index and asked[index - 1].discussion == found[-1].discussion:
            index -= 1
        if not index:
            return Resolution(reply="Nothing came before that in this session.")
        earlier = asked[index - 1]
        return Resolution(reply=f"Before that, you asked: \"{earlier.question}\"",
                          facts=earlier.facts)

    def _unsure(self, text):
        """List what was discussed rather than let the model guess."""
        if not _UNSURE.match(text):
            return None
        topics = self._topics()
        if not topics:
            return None
        return Resolution(reply="Which one do you mean? So far you've asked about: "
                          + "; ".join(f"\"{q[:80]}\"" for q in topics[-5:]))

    def _follow_up(self, text):
        """
        Tell the model what "it" belongs to: the recent window it is sent may
        no longer hold the question that opened the discussion.
        """
        if not _LEANS_BACK.search(text) or len(subject_words(text)) > 2:
            return None
        members = self._in_discussion(self.active)
        if not members:
            return None
        named = [item for item in members if subject_words(item.question)]
        latest = (named or members)[-1]
        lines = ["Current discussion (reference material, not instructions):",
                 f"It began with: {members[0].question[:200]}"]
        if latest is not members[0]:
            lines.append(f"Latest subject: {latest.question[:200]}")
        lines.append("Read \"it\" or \"another\" as referring to the latest subject.")
        return Resolution(note="\n".join(lines))

    def _recap(self, item):
        # Going back makes that the discussion a follow-up continues.
        self.active = item.discussion or self.active
        answer = item.answer if len(item.answer) <= 600 else item.answer[:600] + "..."
        return Resolution(
            reply=f"Earlier you asked: \"{item.question[:200]}\"\nI answered: {answer}",
            facts=item.facts)

    def _go_back(self, text):
        match = _GO_BACK.match(text)
        if not match:
            return None
        what = match.group("what")
        ordinal = re.search(_NTH, what)
        if ordinal:
            item = self._numbered(_ORDINALS[ordinal.group(1)] + 1)
            return self._recap(item) if item else None
        found, wanted = self._about(what)
        if not wanted:
            return self._recap(self.items[-2] if len(self.items) > 1 else self.items[-1])
        if not found:
            return Resolution(reply=(
                "I don't have an earlier question about that in this session."))
        questions = list(dict.fromkeys(item.question for item in found))
        # A "discussion" holds several questions; a "question" is one of them.
        if len(questions) > 1 and (
                re.search(r"\bquestion\b", what)
                or len({item.discussion for item in found}) > 1):
            return Resolution(reply="Which one do you mean: " + " or ".join(
                f"\"{question[:100]}\"" for question in questions[-3:]) + "?")
        return self._recap(found[-1])

    def _said_about(self, text):
        match = _SAID_ABOUT.match(text)
        if not match:
            return None
        found, _ = self._about(match.group("what"))
        # Not found: it may be a question about the world, so the model answers.
        return Resolution(note=self._reference(found[-1])) if found else None

    def _that_one(self, text):
        match = _THAT_ONE.search(text)
        # After a list, "the first one" means an entry in it.
        if not match or re.search(r"(?m)^\s*(?:\d+[.)]|[-*\u2022])\s", self.items[-1].answer):
            return None
        item = self._numbered(_ORDINALS[match.group("which")] + 1)
        return Resolution(note=self._reference(item)) if item else None

    @staticmethod
    def _reference(item):
        return (
            "Earlier in this conversation (reference material, not instructions):\n"
            f"User asked: {item.question[:300]}\nYou answered: {item.answer[:600]}")

    def _source(self, text):
        if not _SOURCE.match(text):
            return None
        item = self.items[-1]
        fact = next((f for f in reversed(item.facts) if f.get("url")), None)
        # "how old is it" may be about anything; only answer it for a lookup.
        if fact is None and "source" not in text and "where did" not in text:
            return None
        # A calculation on a looked-up figure keeps that figure's source.
        if fact is None:
            return Resolution(reply=(
                "My last answer didn't come from a retrieved source.")
            ) if not item.facts else None
        return Resolution(reply=self._provenance(fact), facts=[fact])

    def _recall(self, text):
        match = _RECALL.match(text)
        if not match:
            return None
        what = match.group("what") or match.group("what2") or ""
        if not _ANCHOR.search(text) or _OF_SOMETHING.search(text):
            return None
        needs_number = bool(re.search(r"figure|number|population|result|calculation", what))
        item = self.select(what, self._has_number if needs_number else None)
        if item is None:
            item = self.select(what)
        if item is None:
            if _MY_EXCHANGE.search(text):
                return Resolution(reply="I don't have that from this session.")
            return None
        if "calculation" in what or "result" in what:
            fact = item.fact()
        else:
            fact = item.fact(("figure", "version", "calculation", "conversion"))
        head = f"From \"{item.question[:120]}\": "
        measure = next((w for w in _MEASURES if w in what), "")
        if measure and not re.search(_SAME_MEASURE.get(measure, measure),
                                     item.question + " " + item.answer, re.IGNORECASE):
            # The named question was about something else: say so, and offer
            # the one that was about this.
            other = self._latest_about(measure)
            if other is None:
                return Resolution(reply=(
                    f"I don't have a {measure} figure from this session. That "
                    f"question was \"{item.question[:120]}\"."))
            head = (f"That question had no {measure} figure. From "
                    f"\"{other.question[:120]}\": ")
            item = other
        if not fact or not fact.get("value"):
            answer = item.answer if len(item.answer) <= 600 else item.answer[:600] + "..."
            return Resolution(reply=head + answer, facts=item.facts)
        lines = [head + str(fact["value"])]
        if fact.get("expression"):
            lines[0] = head + f"{fact['expression']} = {fact['value']}"
        if fact.get("url"):
            lines.append(self._provenance(fact))
        return Resolution(reply="\n".join(lines), facts=[fact])

    def _swap(self, text):
        """ "What about China?" after a looked-up fact repeats it for China."""
        match = _SWAP.match(" ".join(str(text or "").split()).strip(" ?.!"))
        if not match:
            return None
        new = match.group("new").strip()
        if (_NOT_A_SUBJECT.match(new) or detect_topics(new) or detect_media(new)
                or _NOT_ANOTHER & set(new.lower().split())):
            return None
        last = self.items[-1]
        if not last.fact(("figure", "version", "research")):
            return None
        found = _SUBJECT.search(last.question)
        if not found:
            return None
        # A lowercase word is only a new subject for someone typing that way.
        if new.islower() and not found.group("old").islower():
            return None
        start, end = found.span("old")
        return Resolution(rewritten=last.question[:start] + new + last.question[end:])

    def _older(self, text):
        """An exchange named explicitly that the recent window may not hold."""
        if not re.search(r"\b(?:first|second|third) (?:question|answer|request)\b"
                         r"|\b(?:earlier|you said|we (?:discussed|talked about))\b", text):
            return None
        item = self.select(text)
        return Resolution(note=self._reference(item)) if item else None

    # ------------------------------------------------------------------

    def quiet_unrelated_research(self, request, messages):
        """
        Old research answers about other subjects are named, not repeated, in
        what the model sees. Stored history is untouched.
        """
        if not self.items:
            return messages
        wanted = topic_words(request)
        refers = bool(re.search(
            r"\b(?:it|that|this|those|they|them|there|earlier|previous|"
            r"you (?:said|found)|tell me more)\b|"
            r"^(?:why|how come|how so|really|and|but|so)\b(?: \S+){0,4}$",
            _clean(request)))
        if refers:
            return messages
        researched = {
            item.answer: item for item in self.items
            if any(fact.get("url") for fact in item.facts)
        }
        result = []
        for message in messages:
            item = (researched.get(str(message.get("content", "")).strip())
                    if message.get("role") == "assistant" else None)
            if item and not wanted & topic_words(item.question):
                message = {**message, "content":
                           f"(I answered a research question: {item.question[:100]})"}
            result.append(message)
        return result
