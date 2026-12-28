"""
Judges retrieved pages and pulls out what they state, without the model.

General signals only: who publishes the page, which versions or figures it
states, and the date each one refers to. It cannot prove a source is right,
and it cannot know about anything the retrieved pages do not mention.
"""

import re
from urllib.parse import urlparse

from core.requirements import asks_for_current, content_words


_GOVERNMENT = re.compile(r"(?:^|\.)(?:gov|gob|gouv|mil)(?:\.[a-z]{2})?$|\.go\.[a-z]{2}$|\.int$")
_INSTITUTIONS = ("europa.eu", "un.org", "worldbank.org", "oecd.org", "imf.org")
_VERSION_WORDS = re.compile(r"\b(?:version|release[ds]?)\b")
_NOT_A_SUBJECT = frozenset(
    "latest current newest recent version release released date stable find "
    "sources source official download downloads today now new".split()
)
_PRERELEASE = re.compile(
    r"\b(?:alpha|beta|release candidate|pre-?release|preview|nightly|"
    r"expected|scheduled|planned|upcoming|will (?:be|arrive|ship))\b"
)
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
_AMOUNT = re.compile(
    r"(?<![\w.])(\d{1,3}(?:,\d{3}){2,}|\d+(?:\.\d+)?\s*(?:million|billion|trillion))",
    re.IGNORECASE)
_SCALES = {"million": 1e6, "billion": 1e9, "trillion": 1e12}


def _subject_words(topic):
    return [w for w in content_words(topic)
            if w not in _NOT_A_SUBJECT and not w.isdigit()]


def is_version_question(topic):
    return bool(_VERSION_WORDS.search(str(topic).casefold()))


def authority(url, topic):
    """2 for an official or primary publisher, 1 for academic, else 0."""
    host = (urlparse(str(url)).hostname or "").casefold()
    if not host:
        return 0
    if _GOVERNMENT.search(host) or any(
        host == name or host.endswith("." + name) for name in _INSTITUTIONS
    ):
        return 2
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
    for number, page in enumerate(pages, 1):
        text = _text(page)
        best = None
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
            if best is None or key > best["key"] or (
                    key == best["key"] and date and not best["date"]):
                best = {"kind": "version", "key": key, "value": match.group(1),
                        "date": date, "source": number,
                        "quote": _quote(text, match.start(), match.end())}
        if best:
            best["official"] = authority(page.get("url"), topic) == 2
            best["url"] = str(page.get("url") or "")
            found.append(best)
    found.sort(key=lambda item: (item["key"], item["official"], bool(item["date"])),
               reverse=True)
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
            if not words <= present or len(sentence) > 400:
                continue
            for match in _AMOUNT.finditer(sentence):
                if _CHANGE.search(sentence[:match.start()].casefold()):
                    continue
                parts = match.group(1).lower().split()
                digits = re.match(r"[\d,.]+", parts[0]).group(0).replace(",", "")
                scale = re.sub(r"[\d,.\s]", "", match.group(1).lower())
                period = _PERIOD.search(sentence)
                period = period.group(0) if period else ""
                year = re.search(r"20\d\d", period)
                item = {"kind": "figure", "value": match.group(1),
                        "amount": float(digits) * _SCALES.get(scale, 1),
                        "period": period, "year": int(year.group(0)) if year else 0,
                        "projection": bool(_PROJECTION.search(sentence.casefold())),
                        "source": number, "quote": sentence.strip()[:240]}
                order = (not item["projection"], item["year"])
                if best is None or order > (not best["projection"], best["year"]):
                    best = item
                break
        if best:
            best["official"] = authority(page.get("url"), topic) == 2
            best["url"] = str(page.get("url") or "")
            found.append(best)
    # Actual figures before projections, then the newest reference period,
    # then the better publisher.
    found.sort(key=lambda item: (not item["projection"], item["year"], item["official"]),
               reverse=True)
    return found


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
        kind = "official source" if item.get("official") else "secondary source"
        if item["kind"] == "version":
            when = item["date"] or "release date not stated next to it"
            label = "newest stable version found" if index == 0 else "also states"
            lines.append(f"- {label}: {item['value']} ({when}) [{item['source']}, {kind}] {item['url']}")
        else:
            when = item["period"] or "not stated"
            note = ", a projection" if item["projection"] else ""
            lines.append(
                f"- {item['value']}{note}; reference period: {when} "
                f"[{item['source']}, {kind}]: \"{item['quote']}\" {item['url']}"
            )
    return "\n".join(lines)


def conflicting(found):
    """True when figures or versions differ by more than rounding."""
    if len(found) < 2:
        return False
    if found[0]["kind"] == "version":
        return len({item["value"] for item in found}) > 1
    values = [item["amount"] for item in found if not item["projection"]]
    return bool(values) and max(values) - min(values) > 0.005 * max(values)
