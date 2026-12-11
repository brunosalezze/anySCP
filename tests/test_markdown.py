"""The Markdown parser behind the editor's preview (no GTK needed)."""

from anyscp import markdown as md


def kinds(source):
    return [(b.kind, b.start, b.end) for b in md.parse(source).blocks]


def test_blocks_and_their_source_lines():
    doc = md.parse("# Title\n\nPara *x*\n\n- [ ] a\n- [x] b\n\n| a | b |\n|:-|-:|\n| 1 | 2 |\n\n"
                   "```py\ncode\n```\n\n> q\n\n## Title\n")
    assert [(b.kind, b.start, b.end) for b in doc.blocks] == [
        ("heading", 0, 1), ("paragraph", 2, 3), ("list", 4, 6), ("table", 7, 10),
        ("code", 11, 14), ("quote", 15, 16), ("heading", 17, 18)]
    heading, _p, tasks, table, code, _q, second = doc.blocks
    assert heading.level == 1 and second.level == 2
    # GitHub-style anchors, made unique
    assert (heading.slug, second.slug) == ("title", "title-1")
    # task items know their line, to tick them in the text
    assert [(i.task, i.line) for i in tasks.items] == [(False, 4), (True, 5)]
    assert table.header == ["a", "b"] and table.rows == [["1", "2"]] and table.align == ["left", "right"]
    assert (code.lang, code.text) == ("py", "code")


def test_setext_headings_and_rules():
    assert kinds("Title\n=====\n\nSub\n---\n\n***\n") == [("heading", 0, 2), ("heading", 3, 5), ("hr", 6, 7)]
    assert [b.level for b in md.parse("A\n=\n\nB\n-\n").blocks] == [1, 2]


def test_table_interrupts_a_paragraph():
    assert kinds("text\n| a | b |\n|---|---|\n| 1 | 2 |\n") == [("paragraph", 0, 1), ("table", 1, 4)]


def test_escaped_pipe_in_table_cell():
    # as in GitHub: "\|" is a pipe in the cell, also in a code span
    table = md.parse("| a | b |\n|---|---|\n| x \\| y | `c \\| d` |\n").blocks[0]
    assert table.rows == [["x | y", "`c | d`"]]


def test_fenced_and_indented_code():
    doc = md.parse("~~~\n# not a heading\n~~~\n\n    indented\n    code\n")
    assert [(b.kind, b.text) for b in doc.blocks] == [("code", "# not a heading"), ("code", "indented\ncode")]


def test_unclosed_fence_runs_to_the_end():
    doc = md.parse("```js\nlet a = 1;\n\nlet b = 2;\n")
    assert [(b.kind, b.end, b.text) for b in doc.blocks] == [("code", 4, "let a = 1;\n\nlet b = 2;")]


def test_nested_lists_and_loose_items():
    doc = md.parse("1. one\n2. two\n   - inner\n\n3. three\n")
    (lst,) = doc.blocks
    assert lst.ordered and lst.first_number == 1 and lst.loose
    assert [b.kind for b in lst.items[1].blocks] == ["paragraph", "list"]


def test_quote_with_lazy_continuation():
    (quote,) = md.parse("> first\nlazy line\n").blocks
    assert quote.kind == "quote" and quote.children[0].text == "first\nlazy line"


def test_html_blocks():
    doc = md.parse('<p align="center">\n  <img src="logo.png" alt="Logo">\n</p>\n\ntext\n')
    assert [b.kind for b in doc.blocks] == ["html", "paragraph"]
    images = md.images_only(md.html_block_nodes(doc.blocks[0].text))
    assert images and images[0][0][2] == "logo.png"


def test_reference_links():
    doc = md.parse("See [the docs][d] and [d].\n\n[d]: https://example.com/docs \"Docs\"\n")
    assert doc.refs == {"d": ("https://example.com/docs", "Docs")}
    nodes = md.parse_inlines(doc.blocks[0].text, doc.refs)
    links = [n for n in nodes if n[0] == "link"]
    assert [(n[2], n[3]) for n in links] == [("https://example.com/docs", "Docs")] * 2


def test_inlines():
    nodes = md.parse_inlines('a **b** `c` [l](u "t") ![i](s)')
    assert nodes == [("text", "a "), ("strong", [("text", "b")]), ("text", " "), ("code", "c"), ("text", " "),
                     ("link", [("text", "l")], "u", "t"), ("text", " "), ("image", "i", "s", "")]


def test_emphasis_rules():
    def markup(text):
        return md.to_markup(md.parse_inlines(text))
    assert markup("*a* _b_ **c** __d__ ***e***") == "<i>a</i> <i>b</i> <b>c</b> <b>d</b> <i><b>e</b></i>"
    assert markup("snake_case_name and 2*3*4") == "snake_case_name and 2<i>3</i>4"
    assert markup("~~gone~~") == "<s>gone</s>"
    assert markup("not * emphasis *") == "not * emphasis *"


def test_markup_is_escaped():
    assert md.to_markup(md.parse_inlines("x <b>y</b> & <z")) == "x <b>y</b> &amp; &lt;z"
    # unknown tags are dropped, the content of script and style too
    assert md.to_markup(md.parse_inlines("<span>a</span><script>alert(1)</script> <b>b</b>")) == "a <b>b</b>"
    assert md.html_block_nodes("<style>\np { color: red }\n</style>") == []
    # a link's address cannot break out of its attribute
    assert md.to_markup(md.parse_inlines('[x](a"b)')) == '<a href="a&quot;b">x</a>'


def test_autolinks_and_bare_urls():
    nodes = md.parse_inlines("go to https://example.com/a_(b). or <mailto:me@example.com>")
    hrefs = [n[2] for n in nodes if n[0] == "link"]
    assert hrefs == ["https://example.com/a_(b)", "mailto:me@example.com"]


def test_hard_breaks_and_escapes():
    assert md.to_markup(md.parse_inlines("a  \nb\\\nc \\*d\\*")) == "a\nb\nc *d*"


def test_code_span_keeps_its_text():
    assert md.parse_inlines("`` a ` b ``") == [("code", "a ` b")]
    assert md.parse_inlines("`*not emphasis*`") == [("code", "*not emphasis*")]


def test_entities():
    assert md.plain_text("&copy; &#169; &#xA9; &bogus;") == "© © © &bogus;"


def test_slugify():
    assert md.slugify("Hello, World! 2.0") == "hello-world-20"
    assert md.slugify("Ünïcode title") == "ünïcode-title"
