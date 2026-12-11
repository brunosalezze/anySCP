# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 anySCP contributors
"""The rendered side of the Markdown editor.

The document is shown with GTK widgets (labels with Pango markup, a source
view for each code block, grids for tables), not a web view: nothing to
bundle, and nothing is fetched from the network.  Each top-level block
becomes a widget that is kept while its source does not change, so that
typing only rebuilds the paragraph being typed.
"""

from __future__ import annotations

import base64
import posixpath
import re
from urllib.parse import unquote, urlsplit

import gi

gi.require_version("Gsk", "4.0")
from gi.repository import Adw, Gdk, GLib, Graphene, Gsk, Gtk, Pango  # noqa: E402

from .. import markdown as md

try:
    gi.require_version("GtkSource", "5")
    from gi.repository import GtkSource
except (ValueError, ImportError):  # pragma: no cover - optional dependency
    GtkSource = None

BULLETS = ("•", "◦", "▪")
MAX_IMAGE_SIZE = 20 * 1024 * 1024
# fence info → GtkSourceView language id
_LANG_ALIASES = {
    "py": "python3", "python": "python3", "python3": "python3", "py3": "python3", "python2": "python",
    "js": "js", "javascript": "js", "node": "js", "mjs": "js", "cjs": "js", "jsx": "jsx",
    "ts": "typescript", "typescript": "typescript", "tsx": "typescript-jsx",
    "sh": "sh", "bash": "sh", "shell": "sh", "zsh": "sh", "console": "sh", "shellsession": "sh", "ksh": "sh",
    "yml": "yaml", "yaml": "yaml", "c++": "cpp", "cxx": "cpp", "hpp": "cpp", "h": "c",
    "cs": "c-sharp", "csharp": "c-sharp", "c#": "c-sharp", "rb": "ruby", "rs": "rust", "md": "markdown",
    "ps1": "powershell", "pwsh": "powershell", "make": "makefile", "mk": "makefile", "kt": "kotlin",
    "golang": "go", "html": "html", "htm": "html", "xml": "xml", "svg": "xml", "plist": "xml",
    "tex": "latex", "patch": "diff", "dockerfile": "dockerfile", "docker": "dockerfile",
    "conf": "ini", "cfg": "ini", "jsonc": "jsonc", "json5": "json", "pl": "perl", "hs": "haskell",
    "vb": "vbnet", "m": "objc", "objective-c": "objc", "nginx": "nginx", "vim": "vim", "viml": "vim",
}
_dark_scheme_cb = None


def source_language(info: str):
    if GtkSource is None or not info:
        return None
    lm = GtkSource.LanguageManager.get_default()
    name = info.strip().lower().lstrip(".")
    lang = lm.get_language(_LANG_ALIASES.get(name, name))
    if lang is None:
        lang = lm.guess_language(f"file.{name}", None)
    return lang


def style_scheme():
    if GtkSource is None:
        return None
    sm = GtkSource.StyleSchemeManager.get_default()
    dark = Adw.StyleManager.get_default().get_dark()
    for name in (("Adwaita-dark", "oblivion") if dark else ("Adwaita", "classic")):
        scheme = sm.get_scheme(name)
        if scheme is not None:
            return scheme
    return None


class _Holder:
    """What the widgets of one top-level block need to know about it later:
    the line it starts on now (blocks above may have grown)."""

    __slots__ = ("start",)

    def __init__(self, start):
        self.start = start


class MarkdownPreview(Gtk.ScrolledWindow):
    """``open_link(href)`` is called for every link clicked; ``toggle_task(line,
    ticked)`` when a task box is ticked; ``load_image(path, callback)`` reads a
    file next to the document and calls ``callback(bytes or None)``."""

    __gtype_name__ = "AnyscpMarkdownPreview"

    def __init__(self, *, base_dir: str, open_link=None, toggle_task=None, load_image=None):
        super().__init__(hscrollbar_policy=Gtk.PolicyType.NEVER, hexpand=True, vexpand=True)
        self.add_css_class("md-preview-scroller")
        self.base_dir = base_dir
        self.open_link = open_link
        self.toggle_task = toggle_task
        self.load_image = load_image
        self.box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=14)
        self.box.add_css_class("md-preview")
        clamp = Adw.Clamp(child=self.box, maximum_size=900, tightening_threshold=640)
        self.set_child(clamp)
        self._shown: list[tuple[md.Block, Gtk.Widget]] = []   # top-level blocks and their widgets
        self._textures: dict[str, Gdk.Texture | None] = {}
        self._waiting: dict[str, list] = {}
        self._code_buffers: list = []
        self._scheme_handler = Adw.StyleManager.get_default().connect("notify::dark", self._on_dark)
        self.connect("destroy", lambda *_a: Adw.StyleManager.get_default().disconnect(self._scheme_handler))

    # ------------------------------------------------------------------ rendering
    def update(self, doc: md.Document, lines: list[str]):
        refs_key = tuple(sorted(doc.refs.items()))
        old: dict[tuple, list[Gtk.Widget]] = {}
        for block, widget in self._shown:
            old.setdefault(widget._md_key, []).append(widget)
        shown = []
        for block in doc.blocks:
            key = (block.kind, "\n".join(lines[block.start:block.end]), refs_key if block.kind != "code" else None)
            reuse = old.get(key)
            if reuse:
                widget = reuse.pop(0)
                widget._md_holder.start = block.start
            else:
                holder = _Holder(block.start)
                widget = self._render(block, doc.refs, 0, holder)
                widget._md_key = key
                widget._md_holder = holder
            shown.append((block, widget))
        # Put the widgets in order, adding the new ones and dropping the old.
        keep = {id(w) for _b, w in shown}
        child = self.box.get_first_child()
        while child is not None:
            nxt = child.get_next_sibling()
            if id(child) not in keep:
                self.box.remove(child)
            child = nxt
        previous = None
        for _block, widget in shown:
            if widget.get_parent() is None:
                self.box.insert_child_after(widget, previous)
            elif widget.get_prev_sibling() is not previous:
                self.box.reorder_child_after(widget, previous)
            previous = widget
        self._shown = shown
        if not shown:
            empty = Gtk.Label(label="Nothing to preview yet", css_classes=["dim-label"], margin_top=24)
            empty._md_key = ("empty",)
            empty._md_holder = _Holder(0)
            self.box.append(empty)
            self._shown = [(md.Block("empty", 0, 1), empty)]

    def _render(self, block: md.Block, refs, depth: int, holder: _Holder) -> Gtk.Widget:
        kind = block.kind
        if kind == "heading":
            label = self._label(md.inline_markup(block.text, refs), "md-h", f"md-h{block.level}")
            label._md_slug = block.slug
            return label
        if kind == "paragraph":
            nodes = md.parse_inlines(block.text, refs)
            images = md.images_only(nodes)
            if images:
                return self._images(images)
            return self._label(md.to_markup(nodes), "md-p")
        if kind == "code":
            return self._code(block.text, block.lang)
        if kind == "quote":
            box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
            box.add_css_class("md-quote")
            for child in block.children:
                box.append(self._render(child, refs, depth, holder))
            return box
        if kind == "list":
            return self._list(block, refs, depth, holder)
        if kind == "table":
            return self._table(block, refs)
        if kind == "hr":
            sep = Gtk.Separator(orientation=Gtk.Orientation.HORIZONTAL)
            sep.add_css_class("md-hr")
            return sep
        if kind == "html":
            nodes = md.html_block_nodes(block.text)
            images = md.images_only(nodes)
            if images:
                return self._images(images, center="center" in block.text.lower())
            if not nodes:
                return Gtk.Box(visible=False)
            return self._label(md.to_markup(nodes), "md-p")
        return Gtk.Box(visible=False)

    def _label(self, markup: str, *css) -> Gtk.Label:
        label = Gtk.Label(wrap=True, wrap_mode=Pango.WrapMode.WORD_CHAR, xalign=0, selectable=True,
                          hexpand=True)
        try:
            # Pango does not know <a> (GtkLabel handles it): check it as a span.
            Pango.parse_markup(_LINK_TAG.sub("<span>", markup).replace("</a>", "</span>"), -1, "\0")
            label.set_markup(markup)
        except GLib.Error:
            label.set_text(re.sub(r"<[^>]*>", "", markup))
        label.connect("activate-link", self._on_link)
        for c in css:
            label.add_css_class(c)
        return label

    def _code(self, text: str, lang: str) -> Gtk.Widget:
        frame = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        frame.add_css_class("md-code")
        if GtkSource is not None:
            buf = GtkSource.Buffer()
            buf.set_text(text)
            language = source_language(lang)
            if language is not None:
                buf.set_language(language)
            scheme = style_scheme()
            if scheme is not None:
                buf.set_style_scheme(scheme)
            self._code_buffers.append(buf)
            view = GtkSource.View(buffer=buf, editable=False, monospace=True, cursor_visible=False,
                                  top_margin=10, bottom_margin=10, left_margin=12, right_margin=12)
            view.add_css_class("md-code-view")
            child = view
        else:
            child = Gtk.Label(label=text, xalign=0, selectable=True, margin_top=10, margin_bottom=10,
                              margin_start=12, margin_end=12)
            child.add_css_class("monospace")
        scroller = Gtk.ScrolledWindow(child=child, hscrollbar_policy=Gtk.PolicyType.AUTOMATIC,
                                      vscrollbar_policy=Gtk.PolicyType.NEVER, propagate_natural_height=True)
        frame.append(scroller)
        return frame

    def _list(self, block, refs, depth, holder) -> Gtk.Widget:
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8 if block.loose else 3)
        box.add_css_class("md-list")
        last = block.first_number + len(block.items) - 1
        for i, item in enumerate(block.items):
            row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
            if item.task is not None:
                marker = Gtk.CheckButton(active=item.task, valign=Gtk.Align.START)
                marker.add_css_class("md-task")
                marker.set_tooltip_text("Tick or untick in the text")
                rel = item.line - holder.start
                marker.connect("toggled", self._on_task_toggled, holder, rel)
            else:
                text = f"{block.first_number + i}." if block.ordered else BULLETS[depth % len(BULLETS)]
                marker = Gtk.Label(label=text, xalign=1, valign=Gtk.Align.START,
                                   width_chars=len(str(last)) + 1 if block.ordered else 2)
                marker.add_css_class("md-bullet")
                if block.ordered:
                    marker.add_css_class("numeric")
            content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8, hexpand=True)
            for child in item.blocks:
                content.append(self._render(child, refs, depth + 1, holder))
            row.append(marker)
            row.append(content)
            box.append(row)
        return box

    def _table(self, block, refs) -> Gtk.Widget:
        grid = Gtk.Grid()
        grid.add_css_class("md-table")
        for c, text in enumerate(block.header):
            grid.attach(self._cell(md.inline_markup(text, refs), block.align[c], "md-th"), c, 0, 1, 1)
        for r, row in enumerate(block.rows):
            for c, text in enumerate(row):
                css = ("md-td", "md-odd") if r % 2 else ("md-td",)
                grid.attach(self._cell(md.inline_markup(text, refs), block.align[c], *css), c, r + 1, 1, 1)
        return _TableScroller(grid)

    def _cell(self, markup, align, *css) -> Gtk.Label:
        label = self._label(markup, *css)
        label.set_hexpand(False)
        label.set_max_width_chars(48)
        label.set_xalign({"center": 0.5, "right": 1.0}.get(align, 0.0))
        return label

    # ------------------------------------------------------------------ images
    def _images(self, images, center=False) -> Gtk.Widget:
        if len(images) == 1:                # a flow box would ask for its full height
            (_kind, alt, src, title), href = images[0]
            widget = self._image(src, alt, title, href)
            widget.set_halign(Gtk.Align.CENTER if center else Gtk.Align.START)
            return widget
        box = Gtk.FlowBox(selection_mode=Gtk.SelectionMode.NONE, column_spacing=6, row_spacing=6,
                          max_children_per_line=40, homogeneous=False,
                          halign=Gtk.Align.CENTER if center else Gtk.Align.START)
        box.add_css_class("md-images")
        for node, href in images:
            _kind, alt, src, title = node
            box.append(self._image(src, alt, title, href))
        return box

    def _image(self, src: str, alt: str, title: str, href: str) -> Gtk.Widget:
        holder = Adw.Bin()                  # the picture replaces "Loading…" in it
        holder.set_tooltip_text(title or alt or src)
        if href:
            click = Gtk.GestureClick()
            click.connect("released", lambda *_a: self._open(href))
            holder.add_controller(click)
            holder.set_cursor_from_name("pointer")
        scheme = urlsplit(src).scheme.lower()
        if scheme == "data":
            data = _data_uri(src)
            texture = _texture(data) if data else None
            holder.set_child(self._picture(texture) if texture else self._missing(alt, "Image cannot be shown"))
            return holder
        if scheme or src.startswith("//"):
            holder.set_child(self._missing(alt, "Images from the web are not loaded"))
            return holder
        path = posixpath.normpath(posixpath.join(self.base_dir, unquote(src.split("#")[0].split("?")[0])))
        if path in self._textures:
            texture = self._textures[path]
            holder.set_child(self._picture(texture) if texture else self._missing(alt, "Image not found"))
            return holder
        holder.set_child(self._missing(alt, "Loading…"))
        waiting = self._waiting.setdefault(path, [])
        waiting.append((holder, alt))
        if len(waiting) == 1 and self.load_image is not None:
            self.load_image(path, lambda data, p=path: self._image_loaded(p, data))
        return holder

    def _image_loaded(self, path, data):
        texture = _texture(data) if data else None
        self._textures[path] = texture
        for holder, alt in self._waiting.pop(path, []):
            holder.set_child(self._picture(texture) if texture else self._missing(alt, "Image not found"))

    def _picture(self, texture) -> Gtk.Widget:
        picture = _Image(texture)
        picture.add_css_class("md-image")
        return picture

    def _missing(self, alt, why) -> Gtk.Widget:
        box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        box.add_css_class("md-image-missing")
        box.append(Gtk.Image(icon_name="image-x-generic-symbolic"))
        label = Gtk.Label(label=alt or "Image", ellipsize=Pango.EllipsizeMode.END, max_width_chars=40)
        box.append(label)
        box.set_tooltip_text(why)
        return box

    def reload_images(self):
        """Read the images again (after a reload): every block is drawn anew
        at the next update."""
        self._textures.clear()
        for _block, widget in self._shown:
            widget._md_key = None

    # ------------------------------------------------------------------ events
    def _on_link(self, _label, uri):
        self._open(uri)
        return True

    def _open(self, href):
        if href.startswith("#"):
            self.scroll_to_anchor(href[1:])
        elif self.open_link is not None:
            self.open_link(href)

    def _on_task_toggled(self, check, holder, rel):
        if self.toggle_task is not None:
            self.toggle_task(holder.start + rel, check.get_active())

    def _on_dark(self, *_a):
        scheme = style_scheme()
        if scheme is not None:
            for buf in self._code_buffers:
                buf.set_style_scheme(scheme)

    # ------------------------------------------------------------------ scrolling
    def _block_top(self, widget) -> float | None:
        ok, point = widget.compute_point(self.box, Graphene.Point())
        return point.y if ok else None

    def scroll_to_anchor(self, slug: str) -> bool:
        slug = unquote(slug).lower()
        for block, widget in self._shown:
            for inner in md.iter_blocks([block]):
                if inner.kind == "heading" and inner.slug == slug:
                    y = self._block_top(widget)
                    if y is not None:
                        self.get_vadjustment().set_value(y - 12)
                        return True
        return False

    def scroll_to_line(self, line: float):
        """Show the source line ``line`` (fractional) at the top."""
        adj = self.get_vadjustment()
        if not self._shown:
            return
        for block, widget in self._shown:
            if block.end > line or block is self._shown[-1][0]:
                top = self._block_top(widget)
                if top is None:
                    return
                height = widget.get_height()
                span = max(1, block.end - block.start)
                frac = min(1.0, max(0.0, (line - block.start) / span))
                adj.set_value(max(0.0, top + frac * height - 12))
                return

    def line_at_top(self) -> float | None:
        """The source line shown at the top of the preview (fractional)."""
        y = self.get_vadjustment().get_value() + 12
        for block, widget in self._shown:
            top = self._block_top(widget)
            if top is None:
                continue
            height = max(1, widget.get_height())
            if y < top + height + 14:
                frac = min(1.0, max(0.0, (y - top) / height))
                return block.start + frac * max(1, block.end - block.start)
        return None


_LINK_TAG = re.compile(r"<a\s[^>]*>")


class _TableScroller(Gtk.ScrolledWindow):
    """A table at its natural width (cells up to 48 characters wide, then
    wrapped), scrolled sideways when the preview is narrower.

    Its height is the grid's at that width: a scrolled window would ask the
    grid for its height at its minimum width, where every cell wraps at
    each word."""

    __gtype_name__ = "AnyscpMarkdownTable"

    def __init__(self, grid: Gtk.Grid):
        super().__init__(hscrollbar_policy=Gtk.PolicyType.AUTOMATIC, vscrollbar_policy=Gtk.PolicyType.NEVER,
                         propagate_natural_width=True, halign=Gtk.Align.START)
        self.grid = grid
        self.set_child(Gtk.Viewport(child=grid, hscroll_policy=Gtk.ScrollablePolicy.NATURAL))

    def do_measure(self, orientation, for_size):
        if orientation == Gtk.Orientation.VERTICAL:
            width = self.grid.measure(Gtk.Orientation.HORIZONTAL, -1)[1]
            height = self.grid.measure(Gtk.Orientation.VERTICAL, width)[0]
            return height, height, -1, -1
        # Not for the height it is given: the grid's own minimum height is
        # that of its minimum width, larger than the one shown.
        minimum, natural, _b, _b = Gtk.ScrolledWindow.do_measure(self, orientation, -1)
        return minimum, natural, -1, -1


class _Image(Gtk.Widget):
    """An image at its own size, scaled down to the width it is given.

    Its height follows its width (a Gtk.Picture that can shrink may be given
    no height at all in a box that scrolls)."""

    __gtype_name__ = "AnyscpMarkdownImage"

    def __init__(self, texture: Gdk.Texture):
        super().__init__(halign=Gtk.Align.START)
        self.texture = texture

    def do_get_request_mode(self):
        return Gtk.SizeRequestMode.HEIGHT_FOR_WIDTH

    def do_measure(self, orientation, for_size):
        w, h = self.texture.get_width(), self.texture.get_height()
        if not w or not h:
            return 0, 0, -1, -1
        if orientation == Gtk.Orientation.HORIZONTAL:
            return min(w, 32), w, -1, -1
        if for_size < 0:                    # from the narrowest to its own size
            return round(h * min(w, 32) / w), h, -1, -1
        height = round(h * min(w, for_size) / w)
        return height, height, -1, -1

    def do_snapshot(self, snapshot):
        w, h = self.texture.get_width(), self.texture.get_height()
        if not w or not h:
            return
        scale = min(1.0, self.get_width() / w, self.get_height() / h)
        rect = Graphene.Rect().init(0, 0, w * scale, h * scale)
        if hasattr(snapshot, "append_scaled_texture"):      # GTK 4.10
            snapshot.append_scaled_texture(self.texture, Gsk.ScalingFilter.TRILINEAR, rect)
        else:
            snapshot.append_texture(self.texture, rect)


def _data_uri(src: str) -> bytes | None:
    m = re.match(r"data:image/[\w.+-]+(;[\w=-]+)*?;base64,(.*)", src, re.S)
    if not m or len(src) > MAX_IMAGE_SIZE * 2:
        return None
    try:
        return base64.b64decode(m.group(2))
    except (ValueError, TypeError):
        return None


def _texture(data: bytes):
    try:
        return Gdk.Texture.new_from_bytes(GLib.Bytes.new(data))
    except (GLib.Error, TypeError):
        return None
