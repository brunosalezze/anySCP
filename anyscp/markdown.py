# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 anySCP contributors
"""A small Markdown parser for the editor's preview.

It covers what README files and notes use: CommonMark blocks (headings,
paragraphs, block quotes, ordered and bullet lists, fenced and indented
code, thematic breaks, HTML blocks, link reference definitions) and the
GitHub additions (tables, task lists, strikethrough, bare URLs).  Each block
keeps the source lines it came from, so that the preview can follow the
editor's scrolling and tick task boxes in the source.

Inline content becomes Pango markup (:func:`to_markup`), which GTK labels
show directly.  No GTK here, so that the parser can be tested on its own.
"""

from __future__ import annotations

import html
import re

from .compat import CODE_FONTS
from dataclasses import dataclass, field

# --------------------------------------------------------------------------
# Blocks
# --------------------------------------------------------------------------


@dataclass
class Block:
    kind: str                       # heading paragraph code quote list table hr html
    start: int                      # first source line (0-based)
    end: int                        # the line after the block
    text: str = ""                  # inline source (heading, paragraph, html) or code
    level: int = 0                  # heading level
    lang: str = ""                  # code: the fence's language
    children: list["Block"] = field(default_factory=list)     # quote
    items: list["ListItem"] = field(default_factory=list)     # list
    ordered: bool = False
    first_number: int = 1
    loose: bool = False             # list items spaced like paragraphs
    header: list[str] = field(default_factory=list)           # table
    align: list[str] = field(default_factory=list)            # "", left, center, right
    rows: list[list[str]] = field(default_factory=list)
    slug: str = ""                  # heading anchor, as GitHub makes it


@dataclass
class ListItem:
    line: int                       # source line of the marker
    blocks: list[Block]
    task: bool | None = None        # None: not a task; else whether it is ticked


@dataclass
class Document:
    blocks: list[Block]
    refs: dict[str, tuple[str, str]]    # label → (url, title)


_FENCE = re.compile(r"^( {0,3})(`{3,}|~{3,})[ \t]*(.*?)[ \t]*$")
_FENCE_CLOSE = re.compile(r"^ {0,3}(`{3,}|~{3,})[ \t]*$")
_ATX = re.compile(r"^ {0,3}(#{1,6})(?:[ \t]+(.*?))?(?:[ \t]+#+)?[ \t]*$")
_HR = re.compile(r"^ {0,3}(?:(?:-[ \t]*){3,}|(?:\*[ \t]*){3,}|(?:_[ \t]*){3,})$")
_QUOTE = re.compile(r"^ {0,3}> ?")
_ITEM = re.compile(r"^( {0,3})([-+*]|\d{1,9}[.)])([ \t]+|$)")
_SETEXT = re.compile(r"^ {0,3}(=+|-+)[ \t]*$")
_TABLE_SEP = re.compile(r"^ {0,3}\|?[ \t]*:?-+:?[ \t]*(?:\|[ \t]*:?-+:?[ \t]*)*\|?[ \t]*$")
_REF_DEF = re.compile(r"^ {0,3}\[([^\]\\]*(?:\\.[^\]\\]*)*)\]:[ \t]*<?([^\s>]*)>?"
                      r"(?:[ \t]+(?:\"([^\"]*)\"|'([^']*)'|\(([^)]*)\)))?[ \t]*$")
_TASK = re.compile(r"^\[([ xX])\](?:[ \t]+|$)")
_HTML_OPEN = re.compile(r"^ {0,3}<(/?)([A-Za-z][A-Za-z0-9-]*)")
_HTML_ALONE = re.compile(r"^ {0,3}</?[A-Za-z][A-Za-z0-9-]*(?:\s+[A-Za-z_:][\w:.-]*(?:\s*=\s*(?:\"[^\"]*\"|"
                         r"'[^']*'|[^\s\"'=<>`]+))?)*\s*/?>[ \t]*$")
# CommonMark's HTML block start conditions 1 (raw text) and 6 (block tags).
_HTML_RAW = {"pre", "script", "style", "textarea"}
_HTML_BLOCK_TAGS = {
    "address", "article", "aside", "base", "basefont", "blockquote", "body", "caption", "center",
    "col", "colgroup", "dd", "details", "dialog", "dir", "div", "dl", "dt", "fieldset", "figcaption",
    "figure", "footer", "form", "frame", "frameset", "h1", "h2", "h3", "h4", "h5", "h6", "head",
    "header", "hr", "html", "iframe", "legend", "li", "link", "main", "menu", "menuitem", "nav",
    "noframes", "ol", "optgroup", "option", "p", "param", "search", "section", "summary", "table",
    "tbody", "td", "tfoot", "th", "thead", "title", "tr", "track", "ul",
}


def _indent(line: str) -> int:
    return len(line) - len(line.lstrip(" "))


def _blank(line: str) -> bool:
    return not line.strip()


def normalize_label(label: str) -> str:
    return " ".join(label.split()).casefold()


def slugify(text: str) -> str:
    """GitHub's heading anchors: lower case, punctuation dropped, spaces
    turned into hyphens."""
    text = re.sub(r"[^\w\- ]", "", text.strip().lower())
    return text.replace(" ", "-")


def plain_text(source: str, refs: dict | None = None) -> str:
    """Inline Markdown as plain text (for anchors and outlines)."""
    return "".join(_plain(node) for node in parse_inlines(source, refs))


def _plain(node) -> str:
    kind = node[0]
    if kind in ("text", "code"):
        return node[1]
    if kind in ("em", "strong", "del", "link", "tag"):
        return "".join(_plain(n) for n in node[1])
    if kind == "image":
        return node[1]
    if kind == "br":
        return " "
    return ""


def _html_start(line: str, in_paragraph: bool) -> int:
    """The CommonMark HTML block that ``line`` starts: 0 for none, 1 for raw
    text (ends at its closing tag), 2 for a comment (ends at ``-->``), else
    6 (ends at a blank line).  A block of any other tag (condition 7) needs
    the tag alone on its line and cannot interrupt a paragraph."""
    s = line.lstrip(" ")
    if len(line) - len(s) > 3 or not s.startswith("<"):
        return 0
    if s.startswith("<!--"):
        return 2
    if s.startswith(("<?", "<![CDATA[")) or re.match(r"<![A-Za-z]", s):
        return 6
    m = _HTML_OPEN.match(line)
    if not m:
        return 0
    name = m.group(2).lower()
    after = line[m.end():m.end() + 2]
    if name in _HTML_RAW and not m.group(1) and (not after or after[0] in " \t>"):
        return 1
    if name in _HTML_BLOCK_TAGS and (not after or after[0] in " \t>" or after == "/>"):
        return 6
    if not in_paragraph and _HTML_ALONE.match(line):
        return 6
    return 0


def _starts_block(line: str) -> bool:
    """Whether ``line`` interrupts a paragraph."""
    if _ATX.match(line) or _HR.match(line) or _QUOTE.match(line) or _FENCE.match(line):
        return True
    if _html_start(line, True):
        return True
    m = _ITEM.match(line)
    if m and line[m.end():].strip():
        marker = m.group(2)
        return not marker[0].isdigit() or marker[:-1] == "1"
    return False


def _is_table_start(lines, i) -> bool:
    if i + 1 >= len(lines) or "|" not in lines[i] or not _TABLE_SEP.match(lines[i + 1]):
        return False
    return len(_split_row(lines[i])) == len(_split_row(lines[i + 1]))


class _Lines:
    """Source lines with their line numbers in the whole document."""

    __slots__ = ("text", "num")

    def __init__(self, text: list[str], num: list[int]):
        self.text = text
        self.num = num


def parse(source: str) -> Document:
    lines = source.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    if lines[-1] == "":
        lines.pop()                 # the end of the last line, not a line
    lines = [_expand_indent(line) for line in lines]
    refs: dict[str, tuple[str, str]] = {}
    blocks = _parse_blocks(_Lines(lines, list(range(len(lines)))), refs)
    _assign_slugs(blocks, {}, refs)
    return Document(blocks, refs)


def _expand_indent(line: str) -> str:
    """Tabs in the indentation count as 4 columns (CommonMark's tab stop)."""
    if "\t" not in line:
        return line
    stripped = line.lstrip(" \t")
    lead = line[:len(line) - len(stripped)]
    return lead.expandtabs(4) + stripped


def _assign_slugs(blocks, seen, refs):
    for b in blocks:
        if b.kind == "heading":
            base = slugify(plain_text(b.text, refs))
            n = seen.get(base, 0)
            seen[base] = n + 1
            b.slug = base if n == 0 else f"{base}-{n}"
        _assign_slugs(b.children, seen, refs)
        for item in b.items:
            _assign_slugs(item.blocks, seen, refs)


def iter_blocks(blocks):
    """Every block, depth first (quotes and list items included)."""
    for b in blocks:
        yield b
        yield from iter_blocks(b.children)
        for item in b.items:
            yield from iter_blocks(item.blocks)


def _parse_blocks(src: _Lines, refs) -> list[Block]:
    lines, nums = src.text, src.num
    n = len(lines)
    blocks: list[Block] = []
    i = 0

    def ln(k):
        if k < n:
            return nums[k]
        return nums[-1] + 1 if nums else 0

    while i < n:
        line = lines[i]
        if _blank(line):
            i += 1
            continue

        m = _FENCE.match(line)
        if m and not (m.group(2)[0] == "`" and "`" in m.group(3)):
            fence_indent, fence = len(m.group(1)), m.group(2)
            lang = m.group(3).split()[0] if m.group(3) else ""
            body = []
            j = i + 1
            while j < n:
                close = _FENCE_CLOSE.match(lines[j])
                if close and close.group(1)[0] == fence[0] and len(close.group(1)) >= len(fence):
                    break
                text = lines[j]
                body.append(text[min(fence_indent, _indent(text)):])
                j += 1
            blocks.append(Block("code", ln(i), ln(min(j + 1, n)), "\n".join(body), lang=html.unescape(lang)))
            i = j + 1
            continue

        m = _ATX.match(line)
        if m:
            blocks.append(Block("heading", ln(i), ln(i + 1), (m.group(2) or "").strip(), level=len(m.group(1))))
            i += 1
            continue

        if _HR.match(line):
            blocks.append(Block("hr", ln(i), ln(i + 1)))
            i += 1
            continue

        if _QUOTE.match(line):
            inner, inner_nums = [], []
            j = i
            while j < n:
                q = _QUOTE.match(lines[j])
                if q:
                    inner.append(lines[j][q.end():])
                elif not _blank(lines[j]) and inner and not _blank(inner[-1]) and not _starts_block(lines[j]):
                    inner.append(lines[j])          # lazy continuation of a paragraph
                else:
                    break
                inner_nums.append(nums[j])
                j += 1
            children = _parse_blocks(_Lines(inner, inner_nums), refs)
            blocks.append(Block("quote", ln(i), ln(j), children=children))
            i = j
            continue

        if _ITEM.match(line):
            block, i = _parse_list(src, i, refs)
            blocks.append(block)
            continue

        if _is_table_start(lines, i):
            header = _split_row(line)
            align = []
            for s in _split_row(lines[i + 1]):
                align.append("center" if s.startswith(":") and s.endswith(":") else
                             "right" if s.endswith(":") else "left" if s.startswith(":") else "")
            rows = []
            j = i + 2
            while j < n and not _blank(lines[j]) and not _starts_block(lines[j]):
                cells = _split_row(lines[j])
                rows.append((cells + [""] * len(header))[:len(header)])
                j += 1
            blocks.append(Block("table", ln(i), ln(j), header=header, align=align, rows=rows))
            i = j
            continue

        kind = _html_start(line, False)
        if kind:
            j = i
            body = []
            if kind == 1:
                end = re.compile(r"</(?:pre|script|style|textarea)>", re.I)
            elif kind == 2:
                end = re.compile(r"-->")
            else:
                end = None
            while j < n:
                if end is None and _blank(lines[j]):
                    break
                body.append(lines[j])
                j += 1
                if end is not None and end.search(lines[j - 1]):
                    break
            blocks.append(Block("html", ln(i), ln(j), "\n".join(body)))
            i = j
            continue

        if _indent(line) >= 4:
            body = []
            j = i
            while j < n and (_blank(lines[j]) or _indent(lines[j]) >= 4):
                body.append(lines[j][4:])
                j += 1
            while body and _blank(body[-1]):
                body.pop()
                j -= 1
            blocks.append(Block("code", ln(i), ln(j), "\n".join(body)))
            i = j
            continue

        # A paragraph: maybe link reference definitions, or a setext heading.
        para = []
        j = i
        while j < n and not _blank(lines[j]):
            if para and (_SETEXT.match(lines[j]) or _starts_block(lines[j]) or _is_table_start(lines, j)):
                break
            para.append(lines[j].lstrip())
            j += 1
        while para:
            d = _REF_DEF.match(para[0])
            if not d:
                break
            label = normalize_label(d.group(1))
            if label and label not in refs:
                refs[label] = (d.group(2), d.group(3) or d.group(4) or d.group(5) or "")
            para.pop(0)
            i += 1
        if para and j < n and _SETEXT.match(lines[j]):
            level = 1 if lines[j].strip()[0] == "=" else 2
            blocks.append(Block("heading", ln(i), ln(j + 1), "\n".join(para).strip(), level=level))
            i = j + 1
            continue
        if para:
            blocks.append(Block("paragraph", ln(i), ln(j), "\n".join(para).rstrip()))
        i = j
    return blocks


def _split_row(line: str) -> list[str]:
    s = line.strip()
    if s.startswith("|"):
        s = s[1:]
    if s.endswith("|") and not s.endswith("\\|"):
        s = s[:-1]
    cells, cur, k = [], [], 0
    code = False
    while k < len(s):
        ch = s[k]
        if ch == "\\" and k + 1 < len(s) and s[k + 1] == "|":
            cur.append("|")
            k += 2
            continue
        if ch == "`":
            code = not code
        if ch == "|" and not code:
            cells.append("".join(cur).strip())
            cur = []
        else:
            cur.append(ch)
        k += 1
    cells.append("".join(cur).strip())
    return cells


def _parse_list(src: _Lines, i: int, refs) -> tuple[Block, int]:
    lines, nums = src.text, src.num
    n = len(lines)
    marker = _ITEM.match(lines[i]).group(2)
    ordered = marker[0].isdigit()
    kind = marker[-1] if ordered else marker    # "." or ")", or the bullet character
    items: list[ListItem] = []
    loose = False
    while i < n:
        m = _ITEM.match(lines[i])
        if not m or (_HR.match(lines[i]) and not ordered):
            break
        mk = m.group(2)
        if mk[0].isdigit() != ordered or (mk[-1] if ordered else mk) != kind:
            break
        indent = len(m.group(1))
        spaces = len(m.group(3))
        rest = lines[i][m.end():]
        if spaces > 4 or not rest.strip():          # content starts one space after the marker
            content = indent + len(mk) + 1
            first_text = (" " * (spaces - 1) + rest) if spaces > 4 else rest
        else:
            content = indent + len(mk) + spaces
            first_text = rest
        body, body_nums = [first_text], [nums[i]]
        item_line = nums[i]
        j = i + 1
        while j < n:
            line = lines[j]
            if _blank(line):
                body.append("")
                body_nums.append(nums[j])
                j += 1
                continue
            if _indent(line) >= content:
                body.append(line[content:])
                body_nums.append(nums[j])
                j += 1
                continue
            if body and not _blank(body[-1]) and not _starts_block(line) and not _ITEM.match(line):
                body.append(line.strip())           # lazy continuation
                body_nums.append(nums[j])
                j += 1
                continue
            break
        # Blank lines at the end belong between the items, not to this one.
        while len(body) > 1 and _blank(body[-1]):
            body.pop()
            body_nums.pop()
            j -= 1
        if any(_blank(b) for b in body[1:]):
            loose = True
        task = None
        t = _TASK.match(body[0])
        if t:
            task = t.group(1) != " "
            body[0] = body[0][t.end():]
        items.append(ListItem(item_line, _parse_blocks(_Lines(body, body_nums), refs), task))
        k = j
        while k < n and _blank(lines[k]):
            k += 1
        if k < n and _ITEM.match(lines[k]) and _indent(lines[k]) < content:
            if k > j:
                loose = True
            i = k
            continue
        i = j
        break
    end_line = nums[i] if i < n else (nums[-1] + 1 if nums else 0)
    return Block("list", items[0].line, end_line, items=items, ordered=ordered,
                 first_number=int(marker[:-1]) if ordered else 1, loose=loose), i


# --------------------------------------------------------------------------
# Inlines
# --------------------------------------------------------------------------
#
# Nodes are tuples: ("text", s) ("code", s) ("br",) ("em"|"strong"|"del", children)
# ("link", children, href, title) ("image", alt, src, title), and
# ("tag", children, pango_open, pango_close) for the inline HTML tags that
# Pango can show (<kbd>, <sub>, …).  Other HTML tags are dropped, their text kept.

_PUNCT = set("!\"#$%&'()*+,-./:;<=>?@[\\]^_`{|}~")
_URL = re.compile(r"(?:https?://|www\.)[^\s<]*[^\s<?!.,:*_~'\")\]]")
_EMAIL_AUTO = re.compile(r"<([A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]+@[A-Za-z0-9](?:[A-Za-z0-9-]*[A-Za-z0-9])?"
                         r"(?:\.[A-Za-z0-9](?:[A-Za-z0-9-]*[A-Za-z0-9])?)*)>")
_URI_AUTO = re.compile(r"<([A-Za-z][A-Za-z0-9+.-]{1,31}:[^\s<>]*)>")
_HTML_TAG = re.compile(r"<(/?)([A-Za-z][A-Za-z0-9-]*)((?:\s+[A-Za-z_:][\w:.-]*(?:\s*=\s*(?:\"[^\"]*\"|'[^']*'|"
                       r"[^\s\"'=<>`]+))?)*)\s*(/?)>|<!--.*?-->", re.S)
_ATTR = re.compile(r"([\w:-]+)\s*=\s*(?:\"([^\"]*)\"|'([^']*)'|([^\s\"'=<>`]+))")
_LINK_TAIL = re.compile(r"\(\s*(?:<([^<>\n]*)>|((?:[^\s()\\]|\\.|\((?:[^\s()\\]|\\.)*\))*))"
                        r"(?:\s+(?:\"((?:[^\"\\]|\\.)*)\"|'((?:[^'\\]|\\.)*)'|\(((?:[^()\\]|\\.)*)\)))?\s*\)", re.S)
_ENTITY = re.compile(r"&(?:#[xX][0-9a-fA-F]{1,6}|#\d{1,7}|[A-Za-z][A-Za-z0-9]{1,31});")
# Tags whose content is not text to show.
_HIDDEN_TAGS = {"script", "style", "template", "title", "head"}
_CODE_FONT = ",".join(CODE_FONTS)
_TT = ("<tt>", "</tt>") if _CODE_FONT == "monospace" else (f'<span font_family="{_CODE_FONT}">', "</span>")
_INLINE_TAGS = {
    "b": ("<b>", "</b>"), "strong": ("<b>", "</b>"), "i": ("<i>", "</i>"), "em": ("<i>", "</i>"),
    "u": ("<u>", "</u>"), "ins": ("<u>", "</u>"), "s": ("<s>", "</s>"), "del": ("<s>", "</s>"),
    "strike": ("<s>", "</s>"), "sub": ("<sub>", "</sub>"), "sup": ("<sup>", "</sup>"),
    "small": ("<small>", "</small>"), "big": ("<big>", "</big>"),
    "code": _TT, "kbd": _TT, "tt": _TT, "samp": _TT,
    "var": ("<i>", "</i>"), "cite": ("<i>", "</i>"),
    "mark": ('<span background="#f6d32d" bgalpha="45%">', "</span>"),
}


class _Delim:
    __slots__ = ("char", "count", "orig", "can_open", "can_close")

    def __init__(self, char, count, can_open, can_close):
        self.char = char
        self.count = count
        self.orig = count
        self.can_open = can_open
        self.can_close = can_close


def parse_inlines(text: str, refs: dict | None = None) -> list:
    refs = refs or {}
    items: list = []                # nodes, and _Delim runs still to be matched
    buf: list[str] = []
    i, n = 0, len(text)

    def flush():
        if buf:
            items.append(("text", "".join(buf)))
            buf.clear()

    while i < n:
        ch = text[i]
        if ch == "\\" and i + 1 < n:
            nxt = text[i + 1]
            if nxt == "\n":
                flush()
                items.append(("br",))
                i += 2
            elif nxt in _PUNCT:
                buf.append(nxt)
                i += 2
            else:
                buf.append(ch)
                i += 1
            continue
        if ch == "`":
            run = 1
            while i + run < n and text[i + run] == "`":
                run += 1
            close = _find_backticks(text, i + run, run)
            if close < 0:
                buf.append("`" * run)
                i += run
                continue
            code = text[i + run:close].replace("\n", " ")
            if len(code) > 2 and code[0] == " " and code[-1] == " " and code.strip():
                code = code[1:-1]
            flush()
            items.append(("code", code))
            i = close + run
            continue
        if ch == "!" and i + 1 < n and text[i + 1] == "[":
            parsed = _parse_link(text, i + 1, refs)
            if parsed:
                label, href, title, end = parsed
                flush()
                items.append(("image", plain_text(label, refs), href, title))
                i = end
                continue
            buf.append("!")
            i += 1
            continue
        if ch == "[":
            parsed = _parse_link(text, i, refs)
            if parsed:
                label, href, title, end = parsed
                flush()
                items.append(("link", _strip_links(parse_inlines(label, refs)), href, title))
                i = end
                continue
            buf.append("[")
            i += 1
            continue
        if ch == "<":
            m = _URI_AUTO.match(text, i) or _EMAIL_AUTO.match(text, i)
            if m:
                target = m.group(1)
                flush()
                href = target if m.re is _URI_AUTO else "mailto:" + target
                items.append(("link", [("text", target)], href, ""))
                i = m.end()
                continue
            m = _HTML_TAG.match(text, i)
            if m:
                flush()
                items.append(("rawtag", (m.group(2) or "").lower(), bool(m.group(1)), bool(m.group(4)),
                              m.group(3) or ""))
                i = m.end()
                continue
            buf.append("<")
            i += 1
            continue
        if ch == "&":
            m = _ENTITY.match(text, i)
            if m:
                buf.append(html.unescape(m.group(0)))
                i = m.end()
                continue
            buf.append("&")
            i += 1
            continue
        if ch in "*_~":
            run = 1
            while i + run < n and text[i + run] == ch:
                run += 1
            if ch == "~" and run > 2:
                buf.append(ch * run)
                i += run
                continue
            before = text[i - 1] if i > 0 else " "
            after = text[i + run] if i + run < n else " "
            left = not after.isspace() and (after not in _PUNCT or before.isspace() or before in _PUNCT)
            right = not before.isspace() and (before not in _PUNCT or after.isspace() or after in _PUNCT)
            if ch == "_":
                can_open = left and (not right or before in _PUNCT)
                can_close = right and (not left or after in _PUNCT)
            else:
                can_open, can_close = left, right
            flush()
            items.append(_Delim(ch, run, can_open, can_close))
            i += run
            continue
        if ch == "\n":
            line = "".join(buf)
            buf.clear()
            if line.endswith("  "):
                buf.append(line.rstrip(" "))
                flush()
                items.append(("br",))
            else:
                buf.append(line.rstrip(" ") + " ")
            i += 1
            continue
        if ch in "hw" and (i == 0 or text[i - 1] in " \t\n(*_~"):
            m = _URL.match(text, i)
            if m:
                url = m.group(0)
                end = m.end()
                # a closing parenthesis belongs to the URL when it balances one in it
                while end < n and text[end] == ")" and url.count("(") > url.count(")"):
                    url += ")"
                    end += 1
                flush()
                items.append(("link", [("text", url)], url if not url.startswith("www.") else "http://" + url, ""))
                i = end
                continue
        buf.append(ch)
        i += 1
    flush()
    _process_emphasis(items)
    nodes = [("text", it.char * it.count) if isinstance(it, _Delim) else it for it in items]
    return _nest_tags(_merge_text(nodes))


def _strip_links(nodes):
    """Links inside a link's text are shown as their text."""
    out = []
    for node in nodes:
        if node[0] == "link":
            out.extend(_strip_links(node[1]))
        elif node[0] in ("em", "strong", "del"):
            out.append((node[0], _strip_links(node[1])))
        else:
            out.append(node)
    return out


def _find_backticks(text, start, run):
    i, n = start, len(text)
    while i < n:
        j = text.find("`" * run, i)
        if j < 0:
            return -1
        k = j + run
        if (j == 0 or text[j - 1] != "`") and (k >= n or text[k] != "`"):
            return j
        while k < n and text[k] == "`":
            k += 1
        i = k
    return -1


def _parse_link(text, i, refs):
    """``[label](dest "title")``, ``[label][ref]``, ``[label][]`` or ``[label]``
    starting at ``text[i] == "["``.  Returns (label, href, title, end) or None."""
    depth, j, n = 0, i, len(text)
    while j < n:
        c = text[j]
        if c == "\\":
            j += 2
            continue
        if c == "`":
            run = 1
            while j + run < n and text[j + run] == "`":
                run += 1
            close = _find_backticks(text, j + run, run)
            j = close + run if close >= 0 else j + run
            continue
        if c == "[":
            depth += 1
        elif c == "]":
            depth -= 1
            if depth == 0:
                break
        j += 1
    if j >= n:
        return None
    label = text[i + 1:j]
    k = j + 1
    if k < n and text[k] == "(":
        m = _LINK_TAIL.match(text, k)
        if m:
            href = m.group(1) if m.group(1) is not None else (m.group(2) or "")
            title = m.group(3) or m.group(4) or m.group(5) or ""
            return label, _unescape(href), _unescape(title), m.end()
    if k < n and text[k] == "[":
        close = text.find("]", k + 1)
        if close >= 0:
            found = refs.get(normalize_label(text[k + 1:close] or label))
            if found:
                return label, found[0], found[1], close + 1
            return None
    found = refs.get(normalize_label(label))
    if found:
        return label, found[0], found[1], j + 1
    return None


def _unescape(s: str) -> str:
    return html.unescape(re.sub(r"\\([!-/:-@\[-`{-~])", r"\1", s))


def _process_emphasis(items):
    """CommonMark's delimiter run algorithm (without its bookkeeping
    shortcuts): each closer is matched with the nearest opener before it."""
    k = 0
    while k < len(items):
        closer = items[k]
        if not isinstance(closer, _Delim) or not closer.can_close or closer.count == 0:
            k += 1
            continue
        found = None
        for o in range(k - 1, -1, -1):
            opener = items[o]
            if not isinstance(opener, _Delim) or opener.char != closer.char or not opener.can_open \
                    or opener.count == 0:
                continue
            if closer.char == "~":
                if opener.count != closer.count:
                    continue
            elif (opener.can_close or closer.can_open) and (opener.orig + closer.orig) % 3 == 0 \
                    and not (opener.orig % 3 == 0 and closer.orig % 3 == 0):
                continue
            found = o
            break
        if found is None:
            if not closer.can_open:
                closer.can_close = False
            k += 1
            continue
        opener = items[found]
        if closer.char == "~":
            use, kind = opener.count, "del"
        else:
            use = 2 if opener.count >= 2 and closer.count >= 2 else 1
            kind = "strong" if use == 2 else "em"
        inner = [("text", it.char * it.count) if isinstance(it, _Delim) else it for it in items[found + 1:k]]
        opener.count -= use
        closer.count -= use
        replacement = ([opener] if opener.count else []) + [(kind, _merge_text(inner))]
        if closer.count:
            replacement.append(closer)
        items[found:k + 1] = replacement
        k = found + len(replacement) - (1 if closer.count else 0)
    return items


def _merge_text(nodes):
    out = []
    for node in nodes:
        if node[0] == "text":
            if not node[1]:
                continue
            if out and out[-1][0] == "text":
                out[-1] = ("text", out[-1][1] + node[1])
                continue
        out.append(node)
    return out


def _attrs(raw: str) -> dict:
    return {k.lower(): html.unescape(a or b or c) for k, a, b, c in _ATTR.findall(raw)}


def _nest_tags(nodes):
    """Pair the inline HTML tags: those Pango can show become ("tag", …)
    nodes, ``<a href>`` a link, ``<img>`` an image, ``<br>`` a line break;
    other tags are dropped and their content kept."""
    out: list = []
    stack: list[tuple[str, list, dict]] = []

    def target():
        return stack[-1][1] if stack else out

    for node in nodes:
        if node[0] in ("em", "strong", "del"):
            node = (node[0], _nest_tags(node[1]))
        elif node[0] == "link":
            node = ("link", _nest_tags(node[1]), node[2], node[3])
        if node[0] != "rawtag":
            target().append(node)
            continue
        name, closing, selfclosing, raw_attrs = node[1:]
        if name == "br":
            target().append(("br",))
            continue
        if name == "img" and not closing:
            a = _attrs(raw_attrs)
            if a.get("src"):
                target().append(("image", a.get("alt", ""), a["src"], a.get("title", "")))
            continue
        if name not in _INLINE_TAGS and name not in _HIDDEN_TAGS and name != "a" or selfclosing or not name:
            continue
        if not closing:
            stack.append((name, [], _attrs(raw_attrs) if name == "a" else {}))
            continue
        if any(t[0] == name for t in stack):
            while stack:
                tag, children, attrs = stack.pop()
                if tag in _HIDDEN_TAGS:
                    pass
                elif tag == "a":
                    made = ("link", children, attrs.get("href", ""), attrs.get("title", ""))
                    target().append(made)
                else:
                    open_, close = _INLINE_TAGS[tag]
                    target().append(("tag", children, open_, close))
                if tag == name:
                    break
    while stack:                    # unclosed tags: their content, without them
        tag, children, _attrs_ = stack.pop()
        if tag not in _HIDDEN_TAGS:
            target().extend(children)
    return out


# --------------------------------------------------------------------------
# Pango markup
# --------------------------------------------------------------------------

def escape(text: str) -> str:
    return (text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
            .replace('"', "&quot;").replace("'", "&#39;"))


CODE_SPAN = f'<span font_family="{_CODE_FONT}" background="#8c8c8c" bgalpha="22%">'


def to_markup(nodes) -> str:
    out = []
    for node in nodes:
        kind = node[0]
        if kind == "text":
            out.append(escape(node[1]))
        elif kind == "code":
            out.append(f"{CODE_SPAN}{escape(node[1])}</span>")
        elif kind == "br":
            out.append("\n")
        elif kind == "em":
            out.append(f"<i>{to_markup(node[1])}</i>")
        elif kind == "strong":
            out.append(f"<b>{to_markup(node[1])}</b>")
        elif kind == "del":
            out.append(f"<s>{to_markup(node[1])}</s>")
        elif kind == "tag":
            out.append(f"{node[2]}{to_markup(node[1])}{node[3]}")
        elif kind == "link":
            inner = to_markup(node[1]) or escape(node[2])
            if node[2]:
                title = f' title="{escape(node[3])}"' if node[3] else ""
                out.append(f'<a href="{escape(node[2])}"{title}>{inner}</a>')
            else:
                out.append(inner)
        elif kind == "image":
            out.append(f"<i>{escape(node[1] or 'image')}</i>")
    return "".join(out)


def inline_markup(text: str, refs: dict | None = None) -> str:
    return to_markup(parse_inlines(text, refs))


def images_only(nodes) -> list | None:
    """The images of a paragraph made of nothing else (images, maybe linked,
    and white space, as in a row of badges or a screenshot): a list of
    (image node, link href or "") pairs, else None."""
    found = []
    for node in nodes:
        if node[0] == "text" and not node[1].strip() or node[0] == "br":
            continue
        if node[0] == "image":
            found.append((node, ""))
        elif node[0] == "link" and node[1] and all(c[0] == "image" or c[0] == "text" and not c[1].strip()
                                                   for c in node[1]):
            found.extend((c, node[2]) for c in node[1] if c[0] == "image")
        else:
            return None
    return found or None


def html_block_nodes(source: str) -> list:
    """An HTML block as inline nodes: its text, the inline tags Pango can
    show, links and images (enough for the ``<p align="center"><img …></p>``
    headers of README files).  Block tags become line breaks."""
    text = re.sub(r"<!--.*?-->", "", source, flags=re.S)
    text = re.sub(r"<(script|style|template|title|head)\b[^>]*>.*?(?:</\1\s*>|$)", "", text, flags=re.S | re.I)
    text = re.sub(r"</?(?:p|div|h[1-6]|li|tr|summary|details|ul|ol|table|center|section|header|footer)\b[^>]*>",
                  "<br>", text, flags=re.I)
    nodes = parse_inlines(" ".join(line.strip() for line in text.split("\n")))
    out: list = []
    for node in nodes:
        if node[0] == "text" and out and out[-1] == ("br",):
            node = ("text", node[1].lstrip())
            if not node[1]:
                continue
        if node == ("br",) and (not out or out[-1] == ("br",)):
            continue
        out.append(node)
    while out and (out[-1] == ("br",) or out[-1][0] == "text" and not out[-1][1].strip()):
        out.pop()
    return out
