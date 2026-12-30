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
from tools.system_info import detect_topics

MAX_EXCHANGES = 100

_ORDINALS = {"first": 0, "second": 1, "third": 2}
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
_ASKED = re.compile(
    rf"^(?:what (?:was|did i ask(?: you)?(?: in)?)|remind me (?:of|what was))"
    rf"(?: my| the)? {_WHICH}(?: question| request| thing i asked)?$"
    rf"|^what did i (?:first|last) ask(?: you)?(?: about)?$"
)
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


def _clean(text):
    return " ".join(str(text or "").lower().replace("\u2019", "'").split()).strip(" ?.!")


@dataclass
class Exchange:
    number: int
    question: str
    answer: str
    facts: list = field(default_factory=list)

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

    def record(self, question, answer, facts=()):
        if not str(question or "").strip() or not str(answer or "").strip():
            return
        self.count += 1
        self.items.append(Exchange(
            self.count, str(question).strip(), str(answer).strip(), list(facts)))
        # The first three stay: they are asked for by their place.
        if len(self.items) > MAX_EXCHANGES:
            del self.items[3]

    # ------------------------------------------------------------------

    def resolve(self, text):
        cleaned = _clean(text)
        if not cleaned or not self.items:
            return Resolution()
        return (self._arithmetic(cleaned) or self._asked(cleaned)
                or self._source(cleaned) or self._recall(cleaned)
                or self._swap(text) or self._older(cleaned) or Resolution())

    def select(self, phrase, need=None):
        """The exchange a phrase points at, or None when it is not clear."""
        phrase = _clean(phrase)
        usable = [item for item in self.items if need is None or need(item)]
        ordinal = re.search(r"\b(first|second|third)\b", phrase)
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

    def _numbered(self, number):
        return next((item for item in self.items if item.number == number), None)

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
                named = (re.search(r"\b(?:first|second|third)\b", ref)
                         or topic_words(ref) - {"previous", "earlier", "last", "found",
                                                "gave", "got", "calculated"})
                source = self.select(ref) if named else self.items[-1]
                if source is None:
                    return Resolution(reply=(
                        f"I don't have a number for \"{ref}\". Which one do you mean?"))
                return self._one_number(source, ref, expression, number)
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
        scales = {"thousand": 1e3, "million": 1e6, "billion": 1e9, "trillion": 1e12}
        values = []
        for digits, scale in re.findall(
                rf"(?<![\w./:-])({_NUMBER})(?![\w/:-])"
                rf"(?:\s*({'|'.join(scales)})\b)?", item.answer, re.IGNORECASE):
            value = digits.replace(",", "")
            if scale:
                value = f"{float(value) * scales[scale.lower()]:.15g}"
            if value not in values:
                values.append(value)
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

    def _asked(self, text):
        match = _ASKED.match(text)
        if not match:
            return None
        which = match.group("which") or ("first" if "first" in text else "last")
        item = (self._numbered(_ORDINALS[which] + 1) if which in _ORDINALS
                else None) or self.items[-1]
        return Resolution(reply=f"You asked: \"{item.question}\"")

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
            return None
        if "calculation" in what or "result" in what:
            fact = item.fact()
        else:
            fact = item.fact(("figure", "version", "calculation", "conversion"))
        head = f"From \"{item.question[:120]}\": "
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
        if item is None:
            return None
        return Resolution(note=(
            "Earlier in this conversation (reference material, not instructions):\n"
            f"User asked: {item.question[:300]}\nYou answered: {item.answer[:600]}"))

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
