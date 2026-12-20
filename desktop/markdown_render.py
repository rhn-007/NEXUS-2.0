"""Markdown to safe HTML for the Assistant page (no Qt).

Supports headings, paragraphs, bold / italic / inline code, links, bullet and
numbered lists, block quotes, tables and fenced code blocks with simple syntax
highlighting. Everything is HTML-escaped first, so model output can never inject
markup, scripts or images.

It is also safe to call on half-written text while a reply is streaming: an
unfinished code block or table is shown as it stands, never raising.

    html, blocks = render("# Title\\n```python\\nprint(1)\\n```")
    blocks[0]  -> ("python", "print(1)")     # for the per-block copy buttons
"""

import html
import keyword
import re

# Colours match the NEXUS palette (amber / gold on black).
COLOUR_KEYWORD = "#FFB050"
COLOUR_STRING = "#E8C88A"
COLOUR_NUMBER = "#FFD9A0"
COLOUR_COMMENT = "#7d6a4a"
COLOUR_CODE_BG = "#0b0d11"
COLOUR_TEXT = "#EADFCB"
COLOUR_HEAD = "#FFC468"
COLOUR_LINK = "#FFB050"

COPY_SCHEME = "nexus-copy"          # links look like nexus-copy:3

PY_KEYWORDS = set(keyword.kwlist) | {"self", "print"}
JS_KEYWORDS = {
    "const", "let", "var", "function", "return", "if", "else", "for", "while",
    "class", "new", "import", "export", "from", "async", "await", "try",
    "catch", "throw", "true", "false", "null", "undefined", "this", "switch",
    "case", "break", "continue", "typeof",
}
SHELL_KEYWORDS = {"if", "then", "else", "fi", "for", "do", "done", "echo", "cd",
                  "set", "pip", "python", "git", "venv", "copy", "dir", "type"}
JSON_KEYWORDS = {"true", "false", "null"}

LANGUAGE_KEYWORDS = {
    "python": PY_KEYWORDS, "py": PY_KEYWORDS,
    "javascript": JS_KEYWORDS, "js": JS_KEYWORDS, "typescript": JS_KEYWORDS,
    "ts": JS_KEYWORDS, "json": JSON_KEYWORDS,
    "bash": SHELL_KEYWORDS, "sh": SHELL_KEYWORDS, "cmd": SHELL_KEYWORDS,
    "bat": SHELL_KEYWORDS, "shell": SHELL_KEYWORDS,
}

TOKEN = re.compile(
    r"(?P<comment>#[^\n]*|//[^\n]*)"
    r"|(?P<string>\"(?:\\.|[^\"\\\n])*\"|'(?:\\.|[^'\\\n])*')"
    r"|(?P<number>\b\d+(?:\.\d+)?\b)"
    r"|(?P<word>[A-Za-z_][A-Za-z0-9_]*)"
)


def highlight(code, language=""):
    """Escape `code` and colour comments, strings, numbers and keywords."""

    keywords = LANGUAGE_KEYWORDS.get((language or "").lower().strip())
    out = []
    position = 0

    for match in TOKEN.finditer(code):
        out.append(html.escape(code[position:match.start()]))
        text = html.escape(match.group(0))
        kind = match.lastgroup

        if kind == "comment":
            out.append(f'<span style="color:{COLOUR_COMMENT}">{text}</span>')
        elif kind == "string":
            out.append(f'<span style="color:{COLOUR_STRING}">{text}</span>')
        elif kind == "number":
            out.append(f'<span style="color:{COLOUR_NUMBER}">{text}</span>')
        elif kind == "word" and keywords and match.group(0) in keywords:
            out.append(f'<b style="color:{COLOUR_KEYWORD}">{text}</b>')
        else:
            out.append(text)

        position = match.end()

    out.append(html.escape(code[position:]))
    return "".join(out)


_INLINE_CODE = re.compile(r"`([^`\n]+)`")
_BOLD = re.compile(r"\*\*(.+?)\*\*|__(.+?)__")
_ITALIC = re.compile(r"(?<![\w*])\*(?!\s)(.+?)(?<!\s)\*(?![\w*])|(?<![\w_])_(?!\s)(.+?)(?<!\s)_(?![\w_])")
_LINK = re.compile(r"\[([^\]\n]+)\]\((https?://[^)\s]+)\)")


def inline(text):
    """Inline formatting on one line of text. Input is escaped first."""

    text = html.escape(text, quote=False)
    codes = []

    def stash(match):
        codes.append(match.group(1))
        return f"\x00{len(codes) - 1}\x00"

    text = _INLINE_CODE.sub(stash, text)
    text = _LINK.sub(
        lambda m: f'<a href="{html.escape(m.group(2), quote=True)}" '
                  f'style="color:{COLOUR_LINK}">{m.group(1)}</a>', text)
    text = _BOLD.sub(lambda m: f"<b>{m.group(1) or m.group(2)}</b>", text)
    text = _ITALIC.sub(lambda m: f"<i>{m.group(1) or m.group(2)}</i>", text)

    def restore(match):
        return (f'<code style="background:{COLOUR_CODE_BG}; color:{COLOUR_STRING}">'
                f'&nbsp;{codes[int(match.group(1))]}&nbsp;</code>')

    return re.sub(r"\x00(\d+)\x00", restore, text)


_HEADING = re.compile(r"^(#{1,6})\s+(.*)$")
_BULLET = re.compile(r"^\s*[-*+]\s+(.*)$")
_NUMBERED = re.compile(r"^\s*(\d+)[.)]\s+(.*)$")
_QUOTE = re.compile(r"^\s*>\s?(.*)$")
_FENCE = re.compile(r"^\s*```\s*([\w+-]*)\s*$")
_TABLE_ROW = re.compile(r"^\s*\|.*\|\s*$")
_TABLE_RULE = re.compile(r"^\s*\|?\s*:?-{2,}:?\s*(\|\s*:?-{2,}:?\s*)*\|?\s*$")

HEADING_SIZES = {1: 20, 2: 18, 3: 16, 4: 15, 5: 14, 6: 14}


def _cells(row):
    row = row.strip()
    if row.startswith("|"):
        row = row[1:]
    if row.endswith("|"):
        row = row[:-1]
    return [cell.strip() for cell in row.split("|")]


def _table(rows):
    header = _cells(rows[0])
    body = [_cells(r) for r in rows[2:]]
    out = ['<table cellspacing="0" cellpadding="6" '
           f'style="border:1px solid #4a3318; margin:6px 0;"><tr>']
    for cell in header:
        out.append(f'<th align="left" style="color:{COLOUR_HEAD}; '
                   f'border-bottom:1px solid #6b4a1e;">{inline(cell)}</th>')
    out.append("</tr>")
    for row in body:
        out.append("<tr>")
        for index in range(len(header)):
            cell = row[index] if index < len(row) else ""
            out.append(f'<td style="border-top:1px solid #2a1d0e;">{inline(cell)}</td>')
        out.append("</tr>")
    out.append("</table>")
    return "".join(out)


def render(text, copy_links=True):
    """
    Return (html, code_blocks). code_blocks is a list of (language, code) in
    order; each rendered block carries a COPY link `nexus-copy:<index>`.
    """

    lines = str(text or "").replace("\r\n", "\n").split("\n")
    out = []
    blocks = []
    paragraph = []
    list_kind = None
    index = 0

    def flush_paragraph():
        if paragraph:
            out.append(f'<p style="margin:4px 0 8px 0;">{"<br>".join(paragraph)}</p>')
            paragraph.clear()

    def close_list():
        nonlocal list_kind
        if list_kind:
            out.append(f"</{list_kind}>")
            list_kind = None

    while index < len(lines):
        line = lines[index]

        fence = _FENCE.match(line)
        if fence:
            flush_paragraph()
            close_list()
            language = fence.group(1)
            code_lines = []
            index += 1
            while index < len(lines) and not _FENCE.match(lines[index]):
                code_lines.append(lines[index])
                index += 1
            index += 1                                  # skip closing fence (or end)
            code = "\n".join(code_lines)
            blocks.append((language, code))
            number = len(blocks) - 1
            copy = (f'<a href="{COPY_SCHEME}:{number}" style="color:{COLOUR_KEYWORD}; '
                    f'text-decoration:none;">COPY</a>') if copy_links else ""
            label = html.escape(language.upper() or "CODE")
            out.append(
                f'<table width="100%" cellspacing="0" cellpadding="8" style="margin:6px 0; '
                f'background:{COLOUR_CODE_BG}; border:1px solid #3a2a14;">'
                f'<tr><td style="color:{COLOUR_COMMENT}; font-size:11px;">{label}</td>'
                f'<td align="right" style="font-size:11px;">{copy}</td></tr>'
                f'<tr><td colspan="2"><pre style="margin:0; color:{COLOUR_TEXT};">'
                f'{highlight(code, language)}</pre></td></tr></table>')
            continue

        if (_TABLE_ROW.match(line) and index + 1 < len(lines)
                and _TABLE_RULE.match(lines[index + 1])):
            flush_paragraph()
            close_list()
            rows = [line, lines[index + 1]]
            index += 2
            while index < len(lines) and _TABLE_ROW.match(lines[index]):
                rows.append(lines[index])
                index += 1
            out.append(_table(rows))
            continue

        heading = _HEADING.match(line)
        if heading:
            flush_paragraph()
            close_list()
            level = len(heading.group(1))
            out.append(f'<p style="margin:12px 0 4px 0; font-size:{HEADING_SIZES[level]}px; '
                       f'color:{COLOUR_HEAD};"><b>{inline(heading.group(2))}</b></p>')
            index += 1
            continue

        bullet = _BULLET.match(line)
        numbered = _NUMBERED.match(line)
        if bullet or numbered:
            flush_paragraph()
            wanted = "ul" if bullet else "ol"
            if list_kind != wanted:
                close_list()
                out.append(f"<{wanted} style=\"margin:2px 0 8px 0;\">")
                list_kind = wanted
            item = bullet.group(1) if bullet else numbered.group(2)
            out.append(f"<li>{inline(item)}</li>")
            index += 1
            continue

        quote = _QUOTE.match(line)
        if quote:
            flush_paragraph()
            close_list()
            quoted = [quote.group(1)]
            index += 1
            while index < len(lines) and _QUOTE.match(lines[index]):
                quoted.append(_QUOTE.match(lines[index]).group(1))
                index += 1
            out.append('<table width="100%" cellspacing="0" cellpadding="6" style="margin:6px 0;">'
                       '<tr><td width="3" style="background:#6b4a1e;"></td>'
                       f'<td style="color:#C9B592;"><i>{"<br>".join(inline(q) for q in quoted)}</i>'
                       '</td></tr></table>')
            continue

        if not line.strip():
            flush_paragraph()
            close_list()
            index += 1
            continue

        close_list()
        paragraph.append(inline(line))
        index += 1

    flush_paragraph()
    close_list()
    return "".join(out), blocks
