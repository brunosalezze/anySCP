"""Structured file formats in the editor: detection, trees, errors, tables."""

import pytest

from anyscp import textformats as tf


def labels(nodes, depth=0):
    out = []
    for n in nodes:
        out.append(("  " * depth) + n.label)
        out += labels(n.children, depth + 1)
    return out


@pytest.mark.parametrize("name, text, kind", [
    ("README.md", "", tf.MARKDOWN), ("notes.markdown", "", tf.MARKDOWN),
    ("data.csv", "", tf.CSV), ("data.tsv", "", tf.TSV),
    ("package.json", "", tf.JSON), ("tsconfig.json", "", tf.JSON), ("log.jsonl", "", tf.JSONL),
    ("pom.xml", "", tf.XML), ("icon.svg", "", tf.XML),
    ("compose.yaml", "", tf.YAML), (".gitlab-ci.yml", "", tf.YAML),
    ("Cargo.toml", "", tf.TOML), ("Cargo.lock", "", tf.TOML), ("setup.cfg", "", tf.INI),
    ("config", '{"a": 1}', tf.JSON), ("app.conf", "[main]\nport = 80\n", tf.INI),
    ("feed", '<?xml version="1.0"?><rss/>', tf.XML),
    ("script.py", "", None), ("notes.txt", "", None), ("Makefile", "", None),
])
def test_kind_for(name, text, kind):
    assert tf.kind_for(name, text) == kind


def test_json_outline_positions_and_counts():
    outline = tf.outline_json('{"a": [1, {"b": null}], "c": "s"}')
    assert outline.error is None
    a, c = outline.nodes
    assert (a.label, a.kind, a.count, a.line, a.col) == ("a", "array", 2, 0, 6)
    assert [(n.label, n.kind) for n in a.children] == [("[0]", "number"), ("[1]", "object")]
    assert (a.children[1].children[0].label, a.children[1].children[0].value) == ("b", "null")
    assert (c.value, c.kind) == ("s", "string")


@pytest.mark.parametrize("text, message", [
    ('{"a": 1,}', "Line 1, column 9: Trailing comma before “}”"),
    ('{\n  "a" 1\n}', "Line 2, column 7: Expected “:” after the property name"),
    ('{"a": tru}', "Line 1, column 7"),
    ('[1, 2', "Line 1, column 6"),
    ('{"a": 1} x', "Line 1, column 10"),
])
def test_json_errors_say_where(text, message):
    error = tf.outline_json(text).error
    assert error is not None and str(error).startswith(message)


def test_json_with_comments():
    text = '{\n  // editor settings\n  "a": 1, /* trailing */\n  "b": [2,],\n}\n'
    assert tf.outline_json(text).error is not None
    assert tf.outline_json(text, lenient=True).error is None
    assert tf.lenient_json("tsconfig.json") and not tf.lenient_json("package.json")


def test_json_lines():
    outline = tf.outline_jsonl('{"a": 1}\n\n{"b": [2]}\n')
    assert outline.error is None
    assert [n.line for n in outline.nodes] == [0, 2]
    error = tf.outline_jsonl('{"a": 1}\n{"b": }\n').error
    assert error.line == 1


def test_format_and_minify_json_keep_numbers():
    text = '{"a":[1,2.50,1e5],"b":{},"c":"\\u00e9"}'
    assert tf.format_json(text, 2) == '{\n  "a": [\n    1,\n    2.50,\n    1e5\n  ],\n  "b": {},\n  "c": "\\u00e9"\n}'
    assert tf.minify_json(tf.format_json(text, "\t")) == text
    with pytest.raises(ValueError):
        tf.format_json('{"a": 1,}')


def test_format_json_refuses_to_drop_comments():
    with pytest.raises(ValueError):
        tf.format_json('{"a": 1 // one\n}', lenient=True)


def test_xml_outline_and_errors():
    outline = tf.outline_xml('<?xml version="1.0"?>\n<project id="p">\n  <name>demo</name>\n  <deps><dep/></deps>\n'
                             '</project>\n')
    assert outline.error is None
    assert labels(outline.nodes) == ["project", "  name", "  deps", "    dep"]
    assert outline.nodes[0].children[0].value == "demo"
    assert (outline.nodes[0].children[0].line, outline.nodes[0].children[0].col) == (2, 2)
    error = tf.outline_xml("<a>\n  <b>\n</a>\n").error
    assert error is not None and error.line == 2


def test_format_xml_keeps_mixed_content_and_declaration():
    text = '<?xml version="1.0" encoding="UTF-8"?><doc><p>Some <b>bold</b> text</p><list><i>1</i></list></doc>'
    assert tf.format_xml(text, 2) == ('<?xml version="1.0" encoding="UTF-8"?>\n<doc>\n'
                                      '  <p>Some <b>bold</b> text</p>\n  <list>\n    <i>1</i>\n  </list>\n</doc>\n')


def test_yaml_outline():
    text = ("# comment\nservices:\n  web:\n    image: nginx\n    ports:\n      - \"80:80\"\n"
            "    command: |\n      run: this\n      not: keys\n  db:\n    image: postgres\n")
    outline = tf.outline_yaml(text)
    assert labels(outline.nodes) == ["services", "  web", "    image", "    ports", "      [0]", "    command",
                                     "  db", "    image"]
    assert outline.nodes[0].children[1].line == 9


def test_yaml_items_with_keys_and_documents():
    outline = tf.outline_yaml("a:\n  - b: 1\n    c: 2\n")
    assert labels(outline.nodes) == ["a", "  [0]", "    b", "    c"]
    docs = tf.outline_yaml("a: 1\n---\nb: 2\n")
    assert [n.label for n in docs.nodes] == ["Document 1", "Document 2"]


def test_yaml_tabs_are_errors():
    error = tf.outline_yaml("a:\n\tb: 1\n").error
    assert error is not None and error.line == 1


def test_toml_outline_and_validation():
    text = ('title = "x"\n\n[server]\nhost = "a"\nports = [\n  80,\n  443,\n]\n\n'
            '[[plugin]]\nname = "p1"\n\n[[plugin]]\nname = "p2"\n')
    outline = tf.outline_toml(text)
    assert outline.error is None
    assert labels(outline.nodes) == ["title", "server", "  host", "  ports", "plugin[0]", "  name",
                                     "plugin[1]", "  name"]
    assert outline.nodes[1].children[1].value.startswith("[")
    error = tf.validate_toml("a = 1\nb = \n")
    assert (error.line, str(error)) == (1, "Line 2, column 5: Invalid value")


def test_ini_outline():
    outline = tf.outline_ini("; comment\nroot = 1\n[main]\nport: 80\nname = demo\n[empty]\n")
    assert labels(outline.nodes) == ["root", "main", "  port", "  name", "empty"]


def test_markdown_outline_is_the_headings():
    outline = tf.outline_markdown("# A\ntext\n## B\n```\n# not\n```\n### C\n# D\n")
    assert labels(outline.nodes) == ["A", "  B", "    C", "D"]


def test_table_rows_and_lines():
    table = tf.parse_table('a,b\n1,"x\ny"\n\n3,4\n', ",")
    assert table.rows == [["a", "b"], ["1", "x\ny"], ["3", "4"]]
    assert table.row_lines == [0, 1, 4]
    assert table.error is None and not table.truncated


def test_table_limits_rows():
    table = tf.parse_table("".join(f"{i}\n" for i in range(50)), ",", max_rows=10)
    assert len(table.rows) == 10 and table.truncated


def test_sniff_delimiter():
    assert tf.sniff_delimiter("a;b;c\n1;2;3\n") == ";"
    assert tf.sniff_delimiter("a\tb\n1\t2\n", tf.TSV) == "\t"
    assert tf.sniff_delimiter("a,b\n1,2\n") == ","


def test_cell_editing_helpers():
    assert tf.cell_span('1,"x, y",3', ",", 1) == (2, 8)
    assert tf.cell_span("1,,3", ",", 1) == (2, 2)
    assert tf.cell_span("1,2", ",", 5) is None
    assert tf.record_end("1,2\n", ",") == 3
    assert tf.record_end('1,"a\nb"\n', ",") == 7
    assert tf.quote_cell('a"b', ",") == '"a""b"'
    assert tf.quote_cell("a,b", ",") == '"a,b"'
    assert tf.quote_cell("a,b", "\t") == "a,b"
    assert tf.quote_cell("plain", ",") == "plain"


def test_detect_indent():
    assert tf.detect_indent("a:\n  b:\n    c: 1\n") == (True, 2)
    assert tf.detect_indent("def f():\n    return 1\n") == (True, 4)
    assert tf.detect_indent("x\n\ty\n\t\tz\n") == (False, None)
    assert tf.detect_indent("no indentation\n") == (None, None)


def test_outline_dispatch_and_formatting():
    assert tf.outline(tf.JSON, '{"a": 1}').nodes[0].label == "a"
    assert tf.outline(tf.JSON, '{"a": 1, // c\n}', "settings.json").error is None
    assert tf.can_format(tf.JSON) and tf.can_format(tf.XML) and not tf.can_format(tf.YAML)
    assert tf.format_text(tf.XML, "<a><b/></a>", 2) == "<a>\n  <b/>\n</a>\n"


@pytest.mark.parametrize("name", ["data.csv", "compose.yaml", "README.md", "Cargo.toml", "app.ts", "run.sh",
                                  "Makefile", "Dockerfile", ".bashrc", "nginx.conf", "notes.txt"])
def test_double_click_edits_text_files(name):
    # what the system lists for a name does not matter: on Windows, Excel takes
    # .csv and .ts is a video
    from anyscp.utils import looks_like_text
    assert looks_like_text(name)


@pytest.mark.parametrize("name", ["photo.png", "doc.pdf", "a.zip", "song.mp3", "word.docx", "prog.exe", "movie.mp4"])
def test_double_click_opens_other_files_with_their_app(name):
    from anyscp.utils import looks_like_text
    assert not looks_like_text(name)
