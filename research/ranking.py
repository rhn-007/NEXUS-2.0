"""
Judges retrieved pages and pulls out what they state, without the model.

General signals only: who publishes the page, which versions or figures it
states, and the date each one refers to. It cannot prove a source is right,
and it cannot know about anything the retrieved pages do not mention.
"""

import re
import time
from urllib.parse import urlparse

from core.requirements import asks_for_current, content_words


_GOVERNMENT = re.compile(
    r"(?:^|\.)(?:gov|gob|gouv|govt|mil)(?:\.[a-z]{2})?$|\.go\.[a-z]{2}$|\.int$"
    r"|(?:^|\.)(?:gc\.ca|admin\.ch)$")
# National statistical offices whose address does not say "government".
_STATISTICS = ("destatis.de", "insee.fr", "istat.it", "ine.es", "cbs.nl",
               "scb.se", "ssb.no", "dst.dk", "stat.fi")
# Open or tertiary reference sites: used when nothing better states a figure.
_REFERENCE = ("wikipedia.org", "wikimedia.org", "wiktionary.org", "fandom.com",
              "britannica.com", "worldometers.info", "answers.com",
              "quora.com", "reddit.com")
_INSTITUTIONS = ("europa.eu", "un.org", "worldbank.org", "oecd.org", "imf.org")
_VERSION_WORDS = re.compile(r"\b(?:version|release[ds]?)\b")
_NOT_A_SUBJECT = frozenset(
    "latest current newest recent version release released date stable find "
    "sources source official download downloads today now new".split()
)
_PRERELEASE = re.compile(
    r"\b(?:alpha|beta|release candidate|pre-?release|preview|nightly|"
    r"expected|scheduled|planned|upcoming|will (?:be|arrive|ship)|"
    r"in development|under development|development (?:branch|version)|"
    r"release schedule|roadmap|what'?s new in|draft)\b"
)
_RELEASED = re.compile(
    r"\b(?:latest|newest|current|stable|download|released|now available)\b")
_ESTIMATE = re.compile(r"\b(?:estimate[ds]?|estimation|provisional|preliminary|approximately|about|around)\b")
_UNIT_NOTE = re.compile(
    r"\b(?:in|unit:?)\s+(ten thousand|thousand|million)s?\b(?!\s+of\b)"
    r"|\((ten thousand|thousand|million)s?\)",
    re.IGNORECASE)
_NARROW = re.compile(
    r"\b(?:population of|price of|stock price|share price|exchange rate)\b")
_BROAD = re.compile(
    r"\b(?:why|how|explain|compare|history|impact|trend|summar\w+|overview|analys\w+)\b")
_PROJECTION = re.compile(r"\b(?:projected|projection|forecast|expected|will|by 20\d\d)\b")
_CHANGE = re.compile(
    r"\b(?:fell|rose|drop(?:ped)?|declin\w*|decreas\w*|increas\w*|grew|shrank|"
    r"lost|gained|down|up)\b[^.\d]{0,20}$")

_MONTH = (r"(?:jan(?:uary|\.)?|feb(?:ruary|\.)?|mar(?:ch|\.)?|apr(?:il|\.)?|may|"
          r"june?\.?|july?\.?|aug(?:ust|\.)?|sep(?:t(?:ember|\.)?|\.)?|"
          r"oct(?:ober|\.)?|nov(?:ember|\.)?|dec(?:ember|\.)?)")
_DATE = re.compile(
    rf"\b{_MONTH}\s+\d{{1,2}},?\s+20\d\d\b|\b\d{{1,2}}\s+{_MONTH}\s+20\d\d\b"
    r"|\b20\d\d-\d\d-\d\d\b", re.IGNORECASE)
_PERIOD = re.compile(
    rf"\b(?:as of|as at|on)\s+(?:(?:\d{{1,2}}\s+)?{_MONTH}\s+(?:\d{{1,2}},?\s+)?)?20\d\d\b"
    rf"|\b{_MONTH}\s+(?:\d{{1,2}},?\s+)?20\d\d\b"
    r"|\b20\d\d\s+(?:census|estimate)\b"
    r"|\b(?:in|for|during|mid-)\s*20\d\d\b", re.IGNORECASE)
_SUBGROUP = re.compile(
    r"\b(?:aged|foreign\w*|male|female|urban|rural|child\w*|elderly|working[- ]age|"
    r"native|immigrant|prefecture|city|province|region)\b", re.IGNORECASE)
_MONTHS = "jan feb mar apr may jun jul aug sep oct nov dec".split()
_NUM = r"(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?"
_SCALE = r"(?:(?:ten thousand|thousand|million|billion|trillion)\b|\u4e07|\u5104)"
_OKU_MAN = r"\d+\s*\u5104\s*\d[\d,]*\s*\u4e07"
_AMOUNT = re.compile(
    rf"(?<![\w.,])({_OKU_MAN}|{_NUM}\s*{_SCALE}|\d{{1,3}}(?:,\d{{3}}){{2,}})", re.IGNORECASE)
# Inside text that names its unit, a shorter grouped number is a figure too.
_UNIT_AMOUNT = re.compile(rf"(?<![\w.,])({_OKU_MAN}|{_NUM}\s*{_SCALE}|\d{{1,3}}(?:,\d{{3}})+)",
                          re.IGNORECASE)
_SCALES = {"thousand": 1e3, "ten thousand": 1e4, "million": 1e6,
           "billion": 1e9, "trillion": 1e12, "\u4e07": 1e4, "\u5104": 1e8}


def _subject_words(topic):
    return [w for w in content_words(topic)
            if w not in _NOT_A_SUBJECT and not w.isdigit()]


def is_version_question(topic):
    return bool(_VERSION_WORDS.search(str(topic).casefold()))


def _on(host, names):
    return any(host == name or host.endswith("." + name) for name in names)


def tier_label(url, topic):
    return {2: "official source", 1: "academic source",
            -1: "general reference"}.get(authority(url, topic), "secondary source")


def authority(url, topic):
    """2 official or primary, 1 academic, -1 general reference, else 0."""
    host = (urlparse(str(url)).hostname or "").casefold()
    if not host:
        return 0
    if _GOVERNMENT.search(host) or _on(host, _INSTITUTIONS + _STATISTICS):
        return 2
    if _on(host, _REFERENCE):
        return -1
    labels = host.split(".")
    # A project's own site ("name.org") is primary for its own releases.
    if is_version_question(topic) and len(labels) >= 2:
        words = _subject_words(topic)
        names = set(words) | {a + b for a, b in zip(words, words[1:])}
        if labels[-2] in names:
            return 2
    if re.search(r"\.(?:edu|ac\.[a-z]{2})$", host):
        return 1
    return 0


def rank(pages, topic):
    """Best sources first; ties keep relevance order."""
    return sorted(pages, key=lambda page: (
        authority(page.get("url"), topic), page.get("relevance_score", 0.0)
    ), reverse=True)


def _text(page):
    return " ".join(str(page.get("full_text") or page.get("content") or "").split())


def _quote(text, start, end):
    return text[max(0, start - 60):end + 60].strip()


def _iso(date):
    """A written date as YYYY-MM-DD, or "" when it cannot be read."""
    cleaned = re.sub(r"[.,]", " ", str(date)).split()
    if len(cleaned) == 1:
        return cleaned[0]
    month_first = not cleaned[0].isdigit()
    month, day = cleaned[:2] if month_first else (cleaned[1], cleaned[0])
    months = "jan feb mar apr may jun jul aug sep oct nov dec".split()
    name = month[:3].casefold()
    if name not in months:
        return ""
    return f"{cleaned[2]}-{months.index(name) + 1:02d}-{int(day):02d}"


def _version_findings(topic, pages):
    words = _subject_words(topic)
    if not words:
        return []
    names = [r"\W{0,2}".join(map(re.escape, words))] + [re.escape(w) for w in words]
    pattern = re.compile(
        rf"\b(?:{'|'.join(names)})\s+(?:version\s+)?v?(\d+(?:\.\d+){{1,3}})"
        r"(?![\d.]*(?:a|b|rc)\d)"
        r"(?![\d.]*\s*(?:%|percent|million|billion|trillion|[kmgt]b\b))", re.IGNORECASE)
    found = []
    today = time.strftime("%Y-%m-%d")
    for number, page in enumerate(pages, 1):
        text = _text(page)
        best = None
        label = f"{page.get('title', '')} {page.get('url', '')}".casefold()
        if re.search(r"in development|/dev/|whatsnew|what's new", label):
            continue
        for match in pattern.finditer(text):
            before = re.split(r"[.!?]\s", text[max(0, match.start() - 40):match.start()])[-1]
            after = re.split(r"[.!?]\s", text[match.end():match.end() + 40])[0]
            if _PRERELEASE.search((before + " " + after).casefold()):
                continue
            key = tuple(int(part) for part in match.group(1).split("."))
            # Only a date that follows closely, before any other version.
            tail = re.split(r"\b\d+\.\d+", text[match.end():match.end() + 90])[0]
            dated = _DATE.search(tail)
            date = dated.group(0) if dated else ""
            if date and _iso(date) > today:
                continue          # announced for later, not released
            # A bare mention of a number is not evidence it was released.
            released = bool(date or _RELEASED.search((before + " " + after).casefold()))
            rank_key = (released, key, bool(date))
            if best is None or rank_key > (best["released"], best["key"], bool(best["date"])):
                best = {"kind": "version", "key": key, "value": match.group(1),
                        "released": released, "date": date, "source": number,
                        "quote": _quote(text, match.start(), match.end())}
        if best:
            best["official"] = authority(page.get("url"), topic) == 2
            best["url"] = str(page.get("url") or "")
            found.append(best)
    found.sort(key=lambda item: (item["released"], item["official"], item["key"],
                                 bool(item["date"])), reverse=True)
    return found


def _figure_findings(topic, pages):
    words = set(_subject_words(topic))
    if not words:
        return []
    found = []
    for number, page in enumerate(pages, 1):
        best = None
        for sentence in re.split(r"(?<=[.!?])\s+(?=[A-Z0-9])", _text(page)):
            present = set(content_words(sentence))
            present |= {w[:-2] for w in present if w.endswith("'s")}
            if len(sentence) > 400 or not (
                    words <= present or _own_total(page, topic, words, sentence)):
                continue
            note = _UNIT_NOTE.search(sentence)
            unit = (note.group(1) or note.group(2)).lower() if note else ""
            for match in (_UNIT_AMOUNT if unit else _AMOUNT).finditer(sentence):
                if _CHANGE.search(sentence[:match.start()].casefold()):
                    continue
                written = match.group(1)
                digits = re.match(r"[\d,.]+", written).group(0)
                scale = written[len(digits):].strip().lower()
                if not scale and unit and digits.count(",") < 2:
                    scale = unit
                amount = float(digits.replace(",", "")) * _SCALES.get(scale, 1)
                value = written
                if re.fullmatch(_OKU_MAN, written):
                    oku, man = written.replace(",", "").rstrip("\u4e07 ").split("\u5104")
                    amount = int(oku) * 1e8 + int(man) * 1e4
                    value = f"{amount / 1e6:.10g} million (source writes {written})"
                    scale = ""
                if scale in ("thousand", "ten thousand", "\u4e07", "\u5104"):
                    value = (f"{amount / 1e6:.10g} million (source writes "
                             f"{digits} {scale})")
                period = _PERIOD.search(sentence)
                period = period.group(0) if period else ""
                year = re.search(r"20\d\d", period)
                projection = bool(_PROJECTION.search(sentence.casefold()))
                if projection and not year:
                    break         # a forecast for no stated time says nothing
                month = re.search(_MONTH, period, re.IGNORECASE)
                item = {"kind": "figure", "value": value, "amount": amount,
                        "month": _MONTHS.index(month.group(0)[:3].casefold()) + 1
                        if month else 0,
                        "period": period, "year": int(year.group(0)) if year else 0,
                        "projection": projection,
                        "basis": "projection" if projection else
                        "estimate" if _ESTIMATE.search(sentence.casefold()) else
                        "reported figure",
                        "source": number, "quote": sentence.strip()[:240]}
                order = (not item["projection"], item["year"], item["month"])
                if best is None or order > (
                        not best["projection"], best["year"], best["month"]):
                    best = item
                break
        if best:
            best["tier"] = authority(page.get("url"), topic)
            best["official"] = best["tier"] == 2
            best["url"] = str(page.get("url") or "")
            found.append(best)
    # Forecasts are only useful when nothing actual was found.
    if any(not item["projection"] for item in found) and not _PROJECTION.search(
            str(topic).casefold()):
        found = [item for item in found if not item["projection"]]
    _mark_unit_errors(found)
    # Actual figures before projections. Among those no more than a year
    # behind the newest, an official publisher comes first and a general
    # reference last; after that the newest reference period wins.
    newest = max((item["year"] for item in found if not item["suspect"]), default=0)

    def standing(item):
        if not item["year"] or item["year"] < newest - 1:
            return 0
        return 3 if item["official"] else 1 if item["tier"] < 0 else 2

    found.sort(key=lambda item: (not item["projection"], not item["suspect"],
                                 standing(item), item["year"], item["month"],
                                 item["tier"]), reverse=True)
    return found


def _own_total(page, topic, words, sentence):
    """
    An official statistics page writes "Total population: ..." and names the
    country only in its heading.
    """
    if "population" not in words or authority(page.get("url"), topic) != 2:
        return False
    # The words must be followed by the figure itself, not by a qualifier
    # ("aged 65 and over"), and the sentence must not be about a group.
    if not re.search(r"\b(?:total|national) population(?:\s*\([^)]*\))?\s*"
                     r"(?::|,|\d|(?:was|is|stood at|reached|total?led|as of)\b)",
                     sentence, re.IGNORECASE) or _SUBGROUP.search(sentence):
        return False
    heading = set(content_words(page.get("title", "")))
    return words - {"population"} <= heading | {w[:-2] for w in heading if w.endswith("'s")}


def _mark_unit_errors(found):
    """A figure ten or more times off a better-supported one is suspect."""
    def standing(item):
        agreeing = sum(
            abs(other["amount"] - item["amount"]) <= 0.02 * item["amount"]
            for other in found)
        return (item["official"], agreeing)

    for item in found:
        item["suspect"] = False
        for other in found:
            low, high = sorted((item["amount"], other["amount"]))
            if low <= 0 or standing(other) <= standing(item):
                continue
            power = round(high / low)
            if power in (10, 100, 1000) and abs(high / low - power) <= 0.05 * power:
                item["suspect"] = True


def findings(topic, question, pages):
    """What each ranked page states, best first. `source` is its 1-based rank."""
    if is_version_question(topic) or is_version_question(question):
        return _version_findings(topic, pages)
    if asks_for_current(question) or asks_for_current(topic):
        return _figure_findings(topic, pages)
    return []


def describe(found):
    """Plain lines a reader can check against the numbered sources."""
    lines = []
    for index, item in enumerate(found[:4]):
        kind = ("official source" if item.get("official") else
                "general reference" if item.get("tier", 0) < 0 else
                "secondary source")
        if item["kind"] == "version":
            when = item["date"] or "release date not stated next to it"
            label = "newest stable version found" if index == 0 else "also states"
            lines.append(f"- {label}: {item['value']} ({when}) [{item['source']}, {kind}] {item['url']}")
        else:
            when = item["period"] or "not stated"
            note = f", {item['basis']}"
            if item.get("suspect"):
                note += ", probably a unit error (off by a power of ten)"
            lines.append(
                f"- {item['value']}{note}; reference period: {when} "
                f"[{item['source']}, {kind}]: \"{item['quote']}\" {item['url']}"
            )
    return "\n".join(lines)


def conflict_note(found):
    """Why the first line was preferred, when the sources disagree."""
    first = found[0]
    if first["kind"] == "version":
        return "The sources disagree; the first line is preferred."
    actual = [item for item in found if not item["projection"]]
    if first["official"]:
        reason = "it is from an official source"
    elif first["year"] >= max((item["year"] for item in actual), default=0):
        reason = "it has the most recent reference period"
    else:
        reason = "it comes from a better source than the newer figure"
    note = f"The sources disagree; the first line is preferred because {reason}."
    if len({item["period"] for item in found if not item["projection"]}) > 1:
        note += " They refer to different periods, which may explain the difference."
    return note


def is_fact_lookup(question):
    """A question for one version or figure, which needs no written brief."""
    text = " ".join(str(question or "").casefold().split())
    # A named year or a second question needs more than the newest figure.
    if (_BROAD.search(text) or re.search(r"\b(?:1[89]|20)\d\d\b", text)
            or re.search(r"\b(?:and|also|then)\s+(?:who|what|where|how|which|"
                         r"is|are|does|tell)\b(?![^?]*\b(?:released?|sources?)\b)", text)):
        return False
    return bool(_NARROW.search(text) or (
        re.search(r"\bversion\b", text)
        and re.search(r"\b(?:latest|current|newest)\b", text)))


def direct_answer(question, found):
    """True when the stated findings already answer the question."""
    return bool(found) and is_fact_lookup(question) and (
        found[0]["kind"] != "version" or found[0]["released"])


def conflicting(found):
    """True when figures or versions differ by more than rounding."""
    if len(found) < 2:
        return False
    if found[0]["kind"] == "version":
        return len({item["value"] for item in found}) > 1
    values = [item["amount"] for item in found if not item["projection"]]
    return bool(values) and max(values) - min(values) > 0.005 * max(values)
