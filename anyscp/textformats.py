# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 anySCP contributors
"""Structured text files for the editor: which kind a file is, its outline
(a tree whose nodes know their place in the text), whether it is valid,
and formatting.  JSON, JSON Lines, XML, YAML, TOML, INI-style files, CSV/TSV
and Markdown.  No GTK here, so that all of it can be tested on its own.
"""

from __future__ import annotations

import bisect
import csv
import io
import json
import posixpath
import re
from dataclasses import dataclass, field

MARKDOWN, CSV, TSV, JSON, JSONL, XML, YAML, TOML, INI = (
    "markdown", "csv", "tsv", "json", "jsonl", "xml", "yaml", "toml", "ini")

KIND_NAMES = {MARKDOWN: "Markdown", CSV: "CSV", TSV: "TSV", JSON: "JSON", JSONL: "JSON Lines",
              XML: "XML", YAML: "YAML", TOML: "TOML", INI: "INI"}

_EXTENSIONS = {
    ".md": MARKDOWN, ".markdown": MARKDOWN, ".mdown": MARKDOWN, ".mkd": MARKDOWN, ".mkdn": MARKDOWN,
    ".mdwn": MARKDOWN, ".mdtext": MARKDOWN, ".mdtxt": MARKDOWN, ".rmd": MARKDOWN,
    ".csv": CSV, ".tsv": TSV, ".tab": TSV,
    ".json": JSON, ".jsonc": JSON, ".json5": JSON, ".geojson": JSON, ".topojson": JSON, ".har": JSON,
    ".webmanifest": JSON, ".ipynb": JSON, ".jsonld": JSON, ".avsc": JSON, ".code-workspace": JSON,
    ".jsonl": JSONL, ".ndjson": JSONL, ".jsonlines": JSONL,
    ".xml": XML, ".svg": XML, ".xsd": XML, ".xsl": XML, ".xslt": XML, ".plist": XML, ".xhtml": XML,
    ".rss": XML, ".atom": XML, ".csproj": XML, ".vbproj": XML, ".fsproj": XML, ".vcxproj": XML,
    ".props": XML, ".targets": XML, ".nuspec": XML, ".resx": XML, ".wsdl": XML, ".kml": XML,
    ".gpx": XML, ".xaml": XML, ".xlf": XML, ".xliff": XML, ".pom": XML, ".rdf": XML, ".xul": XML,
    ".ui": XML, ".glade": XML, ".gresource": XML, ".metainfo": XML, ".mobileconfig": XML,
    ".yaml": YAML, ".yml": YAML,
    ".toml": TOML,
    ".ini": INI, ".cfg": INI, ".desktop": INI, ".service": INI, ".socket": INI, ".timer": INI,
    ".mount": INI, ".target": INI, ".path": INI, ".network": INI, ".netdev": INI, ".link": INI,
    ".editorconfig": INI, ".gitconfig": INI, ".inf": INI, ".reg": INI, ".cnf": INI, ".url": INI,
    ".flatpakref": INI, ".flatpakrepo": INI, ".theme": INI, ".directory": INI, ".properties": INI,
}
_FILENAMES = {
    "cargo.lock": TOML, "pipfile": TOML, "poetry.lock": TOML, "uv.lock": TOML, "pdm.lock": TOML,
    ".gitconfig": INI, ".editorconfig": INI, ".gitmodules": INI, ".npmrc": INI, ".pypirc": INI,
    "setup.cfg": INI, "tox.ini": INI, "pylintrc": INI, ".pylintrc": INI, ".coveragerc": INI,
    "my.cnf": INI, "php.ini": INI, "smb.conf": INI, "krb5.conf": INI, "pacman.conf": INI,
    "composer.lock": JSON, ".babelrc": JSON, ".eslintrc": JSON, ".prettierrc": JSON, ".jshintrc": JSON,
    ".swcrc": JSON, "flake.lock": JSON, ".clang-format": YAML, ".clang-tidy": YAML,
}
# JSON files that allow comments and trailing commas (JSONC)
_LENIENT_JSON = {"tsconfig.json", "jsconfig.json", "settings.json", "launch.json", "tasks.json",
                 "extensions.json", "keybindings.json", "devcontainer.json", ".devcontainer.json",
                 ".eslintrc", ".eslintrc.json", ".babelrc", ".jshintrc", ".swcrc", "tslint.json",
                 "argv.json", "language-configuration.json"}
# GtkSourceView language ids
_LANGUAGES = {"markdown": MARKDOWN, "json": JSON, "jsonc": JSON, "xml": XML, "xslt": XML, "dtd": None,
              "yaml": YAML, "toml": TOML, "ini": INI, "desktop": INI, "csv": CSV, "tsv": TSV}

MAX_STRUCTURE_SIZE = 16 * 1024 * 1024     # bigger files are edited as plain text only


def kind_for(name: str, text: str = "") -> str | None:
    """The structured kind of a file, from its name, or its content when the
    name says nothing (a ``{`` or ``<?xml`` at the start)."""
    lower = posixpath.basename(name).lower()
    if lower in _FILENAMES:
        return _FILENAMES[lower]
    stem, ext = posixpath.splitext(lower)
    if ext in _EXTENSIONS:
        return _EXTENSIONS[ext]
    if lower.endswith((".conf.json", ".json.dist")):
        return JSON
    if not ext or ext in (".conf", ".dist", ".in", ".sample", ".example", ".bak", ".orig"):
        if ext in (".dist", ".sample", ".example", ".bak", ".orig", ".in"):
            inner = kind_for(stem)
            if inner:
                return inner
        head = text.lstrip("﻿ \t\r\n")[:200]
        if head.startswith("<?xml"):
            return XML
        if head[:1] in "{[" and head:
            try:
                json.loads(text)
                return JSON
            except ValueError:
                pass
        if ext == ".conf" and "{" not in text and re.search(r"^\[[^\]\n]+\]\s*$", text, re.M) \
                and re.search(r"^\s*[\w.-]+\s*=", text, re.M):
            return INI                      # sections of key = value, not nginx-style blocks
    return None


def kind_for_language(lang_id: str | None) -> str | None:
    return _LANGUAGES.get(lang_id or "")


def lenient_json(name: str) -> bool:
    lower = posixpath.basename(name).lower()
    return lower in _LENIENT_JSON or lower.endswith((".jsonc", ".json5"))


# --------------------------------------------------------------------------
# Results
# --------------------------------------------------------------------------

@dataclass
class ParseError:
    message: str
    line: int                   # 0-based
    col: int                    # 0-based, in characters

    def __str__(self):
        return f"Line {self.line + 1}, column {self.col + 1}: {self.message}"


@dataclass
class Node:
    label: str                  # key, index, tag or section
    value: str = ""             # a short view of a scalar value
    kind: str = ""              # object array string number bool null element attribute section key item heading
    line: int = 0               # where it starts in the text (0-based)
    col: int = 0
    children: list["Node"] = field(default_factory=list)
    count: int | None = None    # members of an object or array


@dataclass
class Outline:
    nodes: list[Node]
    error: ParseError | None = None
    note: str = ""              # e.g. "Comments are kept as they are"


class _Positions:
    """Offsets in a text to (line, column)."""

    def __init__(self, text: str):
        self.newlines = [m.start() for m in re.finditer("\n", text)]

    def at(self, offset: int) -> tuple[int, int]:
        line = bisect.bisect_left(self.newlines, offset)
        start = self.newlines[line - 1] + 1 if line else 0
        return line, offset - start


def _short(value: str, limit: int = 120) -> str:
    value = value.replace("\n", "⏎").replace("\r", "").replace("\t", " ")
    return value if len(value) <= limit else value[:limit - 1] + "…"


# --------------------------------------------------------------------------
# JSON
# --------------------------------------------------------------------------

_JSON_WS = re.compile(r"[ \t\n\r]*")
_JSON_STR = re.compile(r'"(?:[^"\\\x00-\x1f]|\\(?:["\\/bfnrt]|u[0-9a-fA-F]{4}))*"')
_JSON_NUM = re.compile(r"-?(?:0|[1-9]\d*)(?:\.\d+)?(?:[eE][+-]?\d+)?")
_JSON_LIT = re.compile(r"true\b|false\b|null\b")
_JSON_COMMENT = re.compile(r"//[^\n]*|/\*.*?\*/", re.S)
MAX_DEPTH = 400


class _JSONError(Exception):
    def __init__(self, message, offset):
        super().__init__(message)
        self.message = message
        self.offset = offset


class _JSONReader:
    """A JSON parser that keeps where each value is.  Its tokens come from
    regular expressions, so that large files are read quickly.  ``emit``
    collects the tokens (for formatting)."""

    def __init__(self, text: str, lenient=False, tokens: list | None = None, build=True):
        self.text = text
        self.n = len(text)
        self.lenient = lenient
        self.pos = 0
        self.tokens = tokens
        self.build = build
        self.comments = 0
        self.positions = _Positions(text) if build else None

    def node(self, label, kind, offset, **kw):
        if not self.build:
            return None
        line, col = self.positions.at(offset)
        return Node(label, kind=kind, line=line, col=col, **kw)

    def ws(self):
        text = self.text
        while True:
            self.pos = _JSON_WS.match(text, self.pos).end()
            if self.pos < self.n and text[self.pos] == "/" and self.pos + 1 < self.n \
                    and text[self.pos + 1] in "/*":
                m = _JSON_COMMENT.match(text, self.pos)
                if not self.lenient:
                    raise _JSONError("Comments are not allowed in JSON", self.pos)
                if not m:
                    raise _JSONError("Unterminated comment", self.pos)
                self.comments += 1
                self.pos = m.end()
                continue
            return

    def emit(self, token):
        if self.tokens is not None:
            self.tokens.append(token)

    def document(self) -> list[Node]:
        self.ws()
        if self.pos >= self.n:
            return []
        root = self.value("", 0)
        self.ws()
        if self.pos < self.n:
            raise _JSONError("Unexpected data after the end of the JSON value", self.pos)
        return [root] if root is not None else []

    def value(self, label, depth) -> Node | None:
        text = self.text
        if self.pos >= self.n:
            raise _JSONError("Expected a value, found the end of the file", self.pos)
        ch = text[self.pos]
        start = self.pos
        if ch == "{":
            return self.container(label, depth, "{", "}", "object")
        if ch == "[":
            return self.container(label, depth, "[", "]", "array")
        if ch == '"':
            m = _JSON_STR.match(text, start)
            if not m:
                raise _JSONError(self._string_problem(start), start)
            self.pos = m.end()
            self.emit(m.group(0))
            if not self.build:
                return None
            try:
                shown = json.loads(m.group(0))
            except ValueError:
                shown = m.group(0)[1:-1]
            return self.node(label, "string", start, value=_short(shown))
        m = _JSON_NUM.match(text, start)
        if m and m.end() > start:
            self.pos = m.end()
            if self.pos < self.n and (text[self.pos].isalnum() or text[self.pos] == "."):
                raise _JSONError("Invalid number", start)
            self.emit(m.group(0))
            return self.node(label, "number", start, value=m.group(0))
        m = _JSON_LIT.match(text, start)
        if m:
            self.pos = m.end()
            self.emit(m.group(0))
            return self.node(label, "null" if m.group(0) == "null" else "bool", start, value=m.group(0))
        if ch == "'":
            raise _JSONError("Strings must be in double quotes", start)
        if ch in "}]":
            raise _JSONError(f"Expected a value before “{ch}”", start)
        if ch == ",":
            raise _JSONError("Expected a value before “,”", start)
        word = re.match(r"[A-Za-z_$][\w$]*", text[start:start + 40])
        if word:
            raise _JSONError(f"Unexpected word “{word.group(0)}”"
                             + (": use true, false or null" if word.group(0).lower() in ("true", "false", "null",
                                                                                         "none", "nil") else ""),
                             start)
        raise _JSONError(f"Unexpected character “{ch}”", start)

    def _string_problem(self, start) -> str:
        text = self.text
        i = start + 1
        while i < self.n:
            c = text[i]
            if c == '"':
                return "Invalid string"
            if c == "\\":
                if i + 1 < self.n and text[i + 1] not in '"\\/bfnrtu':
                    return "Invalid escape in a string"
                i += 2
                continue
            if c == "\n":
                return "Unterminated string (line ends before its closing quote)"
            if ord(c) < 0x20:
                return "Control character in a string (use an escape such as \\t)"
            i += 1
        return "Unterminated string"

    def container(self, label, depth, open_, close, kind) -> Node | None:
        if depth >= MAX_DEPTH:
            raise _JSONError("Nested too deeply", self.pos)
        start = self.pos
        self.pos += 1
        self.emit(open_)
        node = self.node(label, kind, start)
        children = node.children if node is not None else None
        self.ws()
        if self.pos < self.n and self.text[self.pos] == close:
            self.pos += 1
            self.emit(close)
            if node is not None:
                node.count = 0
            return node
        index = 0
        while True:
            self.ws()
            if kind == "object":
                if self.pos >= self.n:
                    raise _JSONError("Expected a property name, found the end of the file", self.pos)
                if self.text[self.pos] == close and self.lenient and index:
                    self.pos += 1
                    break
                m = _JSON_STR.match(self.text, self.pos)
                if not m:
                    if self.text[self.pos] == close:
                        raise _JSONError("Trailing comma before “}”", self.pos)
                    raise _JSONError("Expected a property name in double quotes", self.pos)
                self.pos = m.end()
                self.emit(m.group(0))
                key = m.group(0)
                if self.build:
                    try:
                        key = json.loads(key)
                    except ValueError:
                        key = key[1:-1]
                self.ws()
                if self.pos >= self.n or self.text[self.pos] != ":":
                    raise _JSONError("Expected “:” after the property name", self.pos)
                self.pos += 1
                self.emit(":")
                self.ws()
                child = self.value(key, depth + 1)
            else:
                if self.pos < self.n and self.text[self.pos] == close and self.lenient and index:
                    self.pos += 1
                    break
                if self.pos < self.n and self.text[self.pos] == close:
                    raise _JSONError("Trailing comma before “]”", self.pos)
                child = self.value(f"[{index}]", depth + 1)
            if children is not None:
                children.append(child)
            index += 1
            self.ws()
            if self.pos >= self.n:
                raise _JSONError(f"Expected “,” or “{close}”, found the end of the file", self.pos)
            ch = self.text[self.pos]
            if ch == ",":
                self.pos += 1
                self.emit(",")
                continue
            if ch == close:
                self.pos += 1
                break
            raise _JSONError(f"Expected “,” or “{close}”" + (" (a comma is missing)" if ch in '"{[' else ""),
                             self.pos)
        self.emit(close)
        if node is not None:
            node.count = index
        return node


def _json_error(text, exc: _JSONError) -> ParseError:
    line, col = _Positions(text).at(exc.offset)
    return ParseError(exc.message, line, col)


def outline_json(text: str, lenient=False) -> Outline:
    """The members of the document's object or array (or its one value)."""
    reader = _JSONReader(text, lenient)
    try:
        nodes = reader.document()
    except _JSONError as exc:
        return Outline([], _json_error(text, exc))
    if len(nodes) == 1 and nodes[0].kind in ("object", "array"):
        return Outline(nodes[0].children)
    return Outline(nodes)


def outline_jsonl(text: str) -> Outline:
    nodes, error = [], None
    for number, line in enumerate(text.split("\n")):
        if not line.strip():
            continue
        reader = _JSONReader(line)
        try:
            found = reader.document()
        except _JSONError as exc:
            if error is None:
                error = ParseError(exc.message, number, exc.offset)
            continue
        for node in found:
            node.label = f"Line {number + 1}"
            _shift(node, number)
            nodes.append(node)
    return Outline(nodes, error)


def _shift(node: Node, lines: int):
    node.line += lines
    for child in node.children:
        _shift(child, lines)


def format_json(text: str, indent: int | str = 4, lenient=False) -> str:
    """Re-indent JSON, keeping every value exactly as written (numbers such
    as ``1e5`` or ``1.50`` too).  Raises ValueError for invalid JSON, and
    for JSON with comments, which formatting would lose."""
    tokens: list[str] = []
    reader = _JSONReader(text, lenient, tokens=tokens, build=False)
    try:
        reader.document()
    except _JSONError as exc:
        raise ValueError(str(_json_error(text, exc))) from None
    if reader.comments:
        raise ValueError("The file has comments, which formatting would remove")
    unit = indent if isinstance(indent, str) else " " * indent
    out: list[str] = []
    level = 0
    i, n = 0, len(tokens)
    while i < n:
        tok = tokens[i]
        if tok in ("{", "["):
            close = "}" if tok == "{" else "]"
            if i + 1 < n and tokens[i + 1] == close:
                out.append(tok + close)
                i += 2
                continue
            level += 1
            out.append(tok + "\n" + unit * level)
        elif tok in ("}", "]"):
            level -= 1
            out.append("\n" + unit * level + tok)
        elif tok == ",":
            out.append(",\n" + unit * level)
        elif tok == ":":
            out.append(": ")
        else:
            out.append(tok)
        i += 1
    return "".join(out) + ("\n" if text.endswith("\n") else "")


def minify_json(text: str, lenient=False) -> str:
    tokens: list[str] = []
    reader = _JSONReader(text, lenient, tokens=tokens, build=False)
    try:
        reader.document()
    except _JSONError as exc:
        raise ValueError(str(_json_error(text, exc))) from None
    if reader.comments:
        raise ValueError("The file has comments, which minifying would remove")
    return "".join(tokens) + ("\n" if text.endswith("\n") else "")


# --------------------------------------------------------------------------
# XML
# --------------------------------------------------------------------------

def _xml_col(lines: list[str], line: int, byte_col: int) -> int:
    """Expat counts columns in bytes of UTF-8."""
    if line >= len(lines) or lines[line].isascii():
        return byte_col
    return len(lines[line].encode("utf-8")[:byte_col].decode("utf-8", "ignore"))


def _xml_label(name: str, attrs: dict) -> tuple[str, str]:
    for key in ("id", "name", "key", "class", "type", "android:id", "android:name", "x:Name"):
        if key in attrs:
            return name, f'{key}="{_short(attrs[key], 60)}"'
    if attrs:
        k = next(iter(attrs))
        return name, f'{k}="{_short(attrs[k], 60)}"' + (" …" if len(attrs) > 1 else "")
    return name, ""


def outline_xml(text: str) -> Outline:
    from xml.parsers import expat
    lines = text.split("\n")
    parser = expat.ParserCreate()
    parser.buffer_text = True
    roots: list[Node] = []
    stack: list[tuple[Node, list[str]]] = []

    def start(name, attrs):
        label, value = _xml_label(name, attrs)
        line = parser.CurrentLineNumber - 1
        node = Node(label, value=value, kind="element", line=line,
                    col=_xml_col(lines, line, parser.CurrentColumnNumber))
        (stack[-1][0].children if stack else roots).append(node)
        stack.append((node, []))

    def end(_name):
        node, texts = stack.pop()
        content = " ".join(" ".join(texts).split())
        if content and not node.children:
            node.value = _short(content, 80) if not node.value else f"{node.value}  {_short(content, 60)}"
        node.count = len(node.children) or None

    def chars(data):
        if stack:
            stack[-1][1].append(data)

    parser.StartElementHandler = start
    parser.EndElementHandler = end
    parser.CharacterDataHandler = chars
    try:
        parser.Parse(text, True)
    except expat.ExpatError as exc:
        line = (exc.lineno or 1) - 1
        message = expat.ErrorString(exc.code)
        return Outline(roots, ParseError(message[:1].upper() + message[1:], line,
                                         _xml_col(lines, line, exc.offset or 0)))
    return Outline(roots)


def format_xml(text: str, indent: int | str = 4) -> str:
    """Re-indent XML.  Only the white space between elements changes: an
    element with text of its own (mixed content, as in XHTML) or with
    ``xml:space="preserve"`` is written as it is.  Raises ValueError when
    the XML is not well formed."""
    from xml.dom import minidom
    from xml.parsers import expat
    unit = indent if isinstance(indent, str) else " " * indent
    try:
        dom = minidom.parseString(text.encode("utf-8"))
    except expat.ExpatError as exc:
        raise ValueError(f"Line {exc.lineno}: {expat.ErrorString(exc.code)}") from None
    Node_ = minidom.Node
    out: list[str] = []

    def attr(value):
        return '"' + value.replace("&", "&amp;").replace("<", "&lt;").replace('"', "&quot;") \
            .replace("\t", "&#9;").replace("\n", "&#10;").replace("\r", "&#13;") + '"'

    def emit(node, level):
        pad = unit * level
        if node.nodeType == Node_.ELEMENT_NODE:
            kids = [c for c in node.childNodes
                    if not (c.nodeType == Node_.TEXT_NODE and not c.data.strip())]
            text_of_its_own = any(c.nodeType in (Node_.TEXT_NODE, Node_.CDATA_SECTION_NODE) for c in kids)
            if not kids or text_of_its_own or node.getAttribute("xml:space") == "preserve":
                out.append(pad + node.toxml())
                return
            attrs = "".join(f" {name}={attr(value)}" for name, value in node.attributes.items())
            out.append(f"{pad}<{node.tagName}{attrs}>")
            for child in kids:
                emit(child, level + 1)
            out.append(f"{pad}</{node.tagName}>")
        elif node.nodeType == Node_.TEXT_NODE:
            if node.data.strip():
                out.append(pad + node.toxml().strip())
        else:                               # comments, processing instructions, DOCTYPE
            out.append(pad + node.toxml())

    decl = re.match(r"\s*(<\?xml[^>]*\?>)", text)
    if decl:
        out.append(decl.group(1))
    for child in dom.childNodes:
        emit(child, 0)
    return "\n".join(out) + "\n"


# --------------------------------------------------------------------------
# YAML (outline from the indentation; validated by PyYAML when it is there)
# --------------------------------------------------------------------------

_YAML_KEY = re.compile(r"""^((?:"(?:[^"\\]|\\.)*"|'(?:[^']|'')*'"""     # a quoted key,
                       r"""|[^\s#'"?:,\[\]{}\-][^#]*?|-[^\s#][^#]*?))"""  # or a plain one
                       r"""\s*:(?:\s+(.*?))?\s*$""")
_BLOCK_SCALAR = re.compile(r"[|>][+-]?\d*")


def _yaml_value(raw: str | None) -> str:
    if not raw:
        return ""
    raw = re.sub(r"\s+#.*$", "", raw).strip()
    if _BLOCK_SCALAR.fullmatch(raw):
        return "…"
    return _short(raw, 80)


def outline_yaml(text: str) -> Outline:
    """The keys and list items of a YAML file, nested by their columns."""
    docs: list[list[Node]] = [[]]
    stack: list[tuple[int, Node]] = []          # (column, node), innermost last
    items: dict[int, int] = {}                  # id(parent) → its list items so far
    block = None                                # in a block scalar: the column of its owner
    error = None

    def add(node, col):
        (stack[-1][1].children if stack else docs[-1]).append(node)
        stack.append((col, node))

    for number, line in enumerate(text.split("\n")):
        stripped = line.strip()
        indent = len(line) - len(line.lstrip(" "))
        if block is not None:
            if not stripped or indent > block:
                continue
            block = None
        if not stripped or stripped.startswith("#"):
            continue
        if line[indent:indent + 1] == "\t":
            if error is None:
                error = ParseError("Tabs are not allowed in YAML indentation", number, indent)
            continue
        if indent == 0 and (stripped in ("---", "...") or stripped.startswith("--- ")):
            if stripped != "..." and docs[-1]:
                docs.append([])
            stack.clear()
            continue
        col, rest = indent, line[indent:]
        item = None
        while rest == "-" or rest.startswith("- "):
            while stack and (stack[-1][0] > col or stack[-1][0] == col and stack[-1][1].kind == "item"):
                stack.pop()
            key = id(stack[-1][1]) if stack else -len(docs)
            idx = items.get(key, 0)
            items[key] = idx + 1
            item = Node(f"[{idx}]", kind="item", line=number, col=col)
            add(item, col)
            inner = rest[1:].lstrip(" ")
            col += len(rest) - len(inner)
            rest = "" if inner.startswith("#") else inner
        if not rest:
            continue
        m = _YAML_KEY.match(rest)
        if m is None:
            if item is not None:                # "- value"
                item.value = _yaml_value(rest)
                if _BLOCK_SCALAR.fullmatch(re.sub(r"\s+#.*$", "", rest).strip()):
                    block = item.col
            continue
        while stack and stack[-1][0] >= col:
            stack.pop()
        label = m.group(1).strip()
        if len(label) > 1 and label[0] in "'\"" and label[-1] == label[0]:
            label = label[1:-1]
        node = Node(label, value=_yaml_value(m.group(2)), kind="key", line=number, col=col)
        add(node, col)
        if m.group(2) and _BLOCK_SCALAR.fullmatch(re.sub(r"\s+#.*$", "", m.group(2)).strip()):
            block = col
    if len(docs) > 1:
        roots = [Node(f"Document {i + 1}", kind="section", line=d[0].line, children=d)
                 for i, d in enumerate(docs) if d]
    else:
        roots = docs[0]
    _count(roots)
    if error is None:
        error = validate_yaml(text)
    return Outline(roots, error)


def _count(nodes):
    for node in nodes:
        if node.children:
            node.count = len(node.children)
            _count(node.children)


def validate_yaml(text: str) -> ParseError | None:
    try:
        import yaml
    except ImportError:
        return None
    try:
        for _doc in yaml.safe_load_all(text):
            pass
    except yaml.MarkedYAMLError as exc:
        mark = exc.problem_mark or exc.context_mark
        problem = exc.problem or exc.context or "Invalid YAML"
        return ParseError(problem[:1].upper() + problem[1:], mark.line if mark else 0, mark.column if mark else 0)
    except yaml.YAMLError as exc:
        return ParseError(str(exc), 0, 0)
    except RecursionError:
        return None
    return None


# --------------------------------------------------------------------------
# TOML and INI
# --------------------------------------------------------------------------

_TOML_TABLE = re.compile(r"^\s*(\[\[?)\s*([A-Za-z0-9_.\-\"' ]+?)\s*(\]\]?)\s*(?:#.*)?$")
_TOML_KEY = re.compile(r"""^\s*((?:"(?:[^"\\]|\\.)*"|'[^']*'|[A-Za-z0-9_.\- "']+?))\s*=\s*(.*?)\s*$""")
_INI_SECTION = re.compile(r"^\s*\[([^\]]+)\]\s*(?:[#;].*)?$")
_INI_KEY = re.compile(r"^\s*([^=:#;\s\[][^=:]*?)\s*[=:]\s*(.*?)\s*$")


def outline_toml(text: str) -> Outline:
    roots: list[Node] = []
    current: Node | None = None
    arrays: dict[str, int] = {}
    multiline = None
    for number, line in enumerate(text.split("\n")):
        if multiline:
            if multiline in line:
                multiline = None
            continue
        m = _TOML_TABLE.match(line)
        if m and m.group(1) == "[[":
            name = m.group(2)
            idx = arrays.get(name, 0)
            arrays[name] = idx + 1
            current = Node(f"{name}[{idx}]", kind="section", line=number)
            roots.append(current)
            continue
        if m:
            current = Node(m.group(2), kind="section", line=number)
            roots.append(current)
            continue
        k = _TOML_KEY.match(line)
        if k and not line.lstrip().startswith("#"):
            value = k.group(2)
            for quote in ('"""', "'''"):
                if value.startswith(quote) and value.count(quote) == 1:
                    multiline = quote
            value = re.sub(r"\s+#[^\"']*$", "", value)
            if value in ("[", "{"):
                value += " … " + ("]" if value == "[" else "}")      # spread over several lines
            node = Node(k.group(1).strip().strip("\"'"), value=_short(value, 80),
                        kind="key", line=number, col=len(line) - len(line.lstrip()))
            (current.children if current is not None else roots).append(node)
    _count(roots)
    return Outline(roots, validate_toml(text))


def validate_toml(text: str) -> ParseError | None:
    try:
        import tomllib
    except ImportError:
        return None
    try:
        tomllib.loads(text)
    except tomllib.TOMLDecodeError as exc:
        message = str(exc)
        m = re.search(r"\(at line (\d+), column (\d+)\)", message)
        if m:
            message = message[:m.start()].strip()
            return ParseError(message, int(m.group(1)) - 1, int(m.group(2)) - 1)
        m = re.search(r"\(at end of document\)", message)
        lines = text.split("\n")
        return ParseError(message[:m.start()].strip() if m else message, len(lines) - 1, len(lines[-1]))
    return None


def outline_ini(text: str) -> Outline:
    roots: list[Node] = []
    current: Node | None = None
    for number, line in enumerate(text.split("\n")):
        stripped = line.strip()
        if not stripped or stripped[0] in "#;":
            continue
        m = _INI_SECTION.match(line)
        if m:
            current = Node(m.group(1).strip(), kind="section", line=number)
            roots.append(current)
            continue
        k = _INI_KEY.match(line)
        if k:
            node = Node(k.group(1), value=_short(k.group(2), 80), kind="key", line=number,
                        col=len(line) - len(line.lstrip()))
            (current.children if current is not None else roots).append(node)
    _count(roots)
    return Outline(roots)


def outline_markdown(text: str) -> Outline:
    from . import markdown
    doc = markdown.parse(text)
    roots: list[Node] = []
    stack: list[tuple[int, Node]] = []
    for block in doc.blocks:
        if block.kind != "heading":
            continue
        node = Node(markdown.plain_text(block.text, doc.refs) or "(untitled)", kind="heading", line=block.start)
        node.value = f"h{block.level}"
        while stack and stack[-1][0] >= block.level:
            stack.pop()
        (stack[-1][1].children if stack else roots).append(node)
        stack.append((block.level, node))
    return Outline(roots)


def outline(kind: str, text: str, name: str = "") -> Outline:
    if kind == JSON:
        return outline_json(text, lenient_json(name))
    if kind == JSONL:
        return outline_jsonl(text)
    if kind == XML:
        return outline_xml(text)
    if kind == YAML:
        return outline_yaml(text)
    if kind == TOML:
        return outline_toml(text)
    if kind == INI:
        return outline_ini(text)
    if kind == MARKDOWN:
        return outline_markdown(text)
    return Outline([])


def can_format(kind: str | None) -> bool:
    return kind in (JSON, XML)


def format_text(kind: str, text: str, indent: int | str = 4, name: str = "") -> str:
    if kind == JSON:
        return format_json(text, indent, lenient_json(name))
    if kind == XML:
        return format_xml(text, indent)
    raise ValueError("This kind of file cannot be formatted")


# --------------------------------------------------------------------------
# CSV / TSV
# --------------------------------------------------------------------------

@dataclass
class Table:
    rows: list[list[str]]
    row_lines: list[int]            # the line each row starts on
    delimiter: str
    error: ParseError | None = None
    truncated: bool = False


MAX_TABLE_ROWS = 200_000


def sniff_delimiter(text: str, kind: str = CSV) -> str:
    if kind == TSV:
        return "\t"
    sample = "\n".join(text.split("\n", 50)[:50])
    try:
        return csv.Sniffer().sniff(sample, delimiters=",;\t|").delimiter
    except csv.Error:
        pass
    counts = {d: sample.count(d) for d in ",;\t|"}
    best = max(counts, key=counts.get)
    return best if counts[best] else ","


def parse_table(text: str, delimiter: str, max_rows: int = MAX_TABLE_ROWS) -> Table:
    rows, row_lines = [], []
    reader = csv.reader(io.StringIO(text, newline=""), delimiter=delimiter, strict=False)
    truncated = False
    error = None
    start = 0
    try:
        for row in reader:
            if row:                         # blank lines are not rows
                if len(rows) >= max_rows:
                    truncated = True
                    break
                rows.append(row)
                row_lines.append(start)
            start = reader.line_num
    except csv.Error as exc:
        error = ParseError(str(exc)[:1].upper() + str(exc)[1:], start, 0)
    return Table(rows, row_lines, delimiter, error, truncated)


def cell_span(row_text: str, delimiter: str, column: int) -> tuple[int, int] | None:
    """Where field ``column`` of the record starting ``row_text`` is: (start,
    end) offsets, quotes included; None when the record has fewer fields."""
    i, n, col = 0, len(row_text), 0
    while True:
        start = i
        if i < n and row_text[i] == '"':
            i += 1
            while i < n:
                if row_text[i] == '"':
                    if i + 1 < n and row_text[i + 1] == '"':
                        i += 2
                        continue
                    i += 1
                    break
                i += 1
            while i < n and row_text[i] not in (delimiter, "\n", "\r"):
                i += 1
        else:
            while i < n and row_text[i] not in (delimiter, "\n", "\r"):
                i += 1
        if col == column:
            return start, i
        if i >= n or row_text[i] != delimiter:
            return None
        i += 1
        col += 1


def record_end(row_text: str, delimiter: str) -> int:
    """The offset where the record starting ``row_text`` ends (before its
    line break)."""
    i, n = 0, len(row_text)
    quoted = False
    while i < n:
        c = row_text[i]
        if c == '"':
            quoted = not quoted
        elif c == "\n" and not quoted:
            return i
        i += 1
    return n


def quote_cell(value: str, delimiter: str) -> str:
    if any(c in value for c in (delimiter, '"', "\n", "\r")) or value != value.strip(" "):
        return '"' + value.replace('"', '""') + '"'
    return value


# --------------------------------------------------------------------------
# Indentation
# --------------------------------------------------------------------------

def detect_indent(text: str, limit: int = 2000) -> tuple[bool | None, int | None]:
    """(spaces?, width) as the file indents, or None where it does not say."""
    tabs = spaces = 0
    widths: dict[int, int] = {}
    prev = 0
    for line in text.split("\n", limit)[:limit]:
        if not line.strip():
            continue
        if line[0] == "\t":
            tabs += 1
            continue
        n = len(line) - len(line.lstrip(" "))
        if n and line[n:n + 1] not in ("*",):      # not a C comment's continuation
            spaces += 1
            diff = abs(n - prev)
            if diff >= 2:
                widths[diff] = widths.get(diff, 0) + 1
        prev = n
    if not tabs and not spaces:
        return None, None
    if tabs > spaces:
        return False, None
    width = None
    if widths:
        best = max(widths, key=lambda w: (widths[w], -w))
        width = best if best in (2, 3, 4, 8) else None
    return True, width
