# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 anySCP contributors
"""Built-in text editor (GtkSourceView 5) for local and remote files.

Besides the text, a structured file is shown the way it reads best, next
to it or instead of it: Markdown rendered, CSV/TSV as a table whose cells
can be edited, and JSON, XML, YAML, TOML and INI files as a tree that takes
you to the line of each node and tells whether the file is valid.
"""

from __future__ import annotations

import itertools
import posixpath
import re
import threading
from urllib.parse import unquote, urlsplit

import gi
from gi.repository import Adw, Gdk, Gio, GLib, GObject, Graphene, Gsk, Gtk, Pango

try:
    gi.require_version("GtkSource", "5")
    from gi.repository import GtkSource
    GtkSource.init()
except (ValueError, ImportError):  # pragma: no cover - optional dependency
    GtkSource = None

if GtkSource is not None:
    class SourceView(GtkSource.View):
        """GtkSourceView, with a frame around the current match of the find
        box (VS Code's orange).  Drawn over the text: GtkSourceView keeps its
        own match marks over any other tag."""

        __gtype_name__ = "AnyscpSourceView"

        def __init__(self, **kwargs):
            super().__init__(**kwargs)
            self.current_match: tuple[Gtk.TextMark, Gtk.TextMark] | None = None

        def do_snapshot_layer(self, layer, snapshot):
            GtkSource.View.do_snapshot_layer(self, layer, snapshot)
            if layer != Gtk.TextViewLayer.ABOVE_TEXT or self.current_match is None:
                return
            buf = self.get_buffer()
            start, end = (buf.get_iter_at_mark(m) for m in self.current_match)
            color = Gdk.RGBA()
            color.parse("#ffa348" if Adw.StyleManager.get_default().get_dark() else "#e66100")
            it = start.copy()
            while it.compare(end) < 0:              # a frame for each line of it
                stop = it.copy()
                if not stop.ends_line():
                    stop.forward_to_line_end()
                if stop.compare(end) > 0:
                    stop = end.copy()
                a, b = self.get_iter_location(it), self.get_iter_location(stop)
                y, height = self.get_line_yrange(it)
                x0, x1 = a.x, max(b.x, a.x + 4)
                rect = Gsk.RoundedRect()
                rect.init_from_rect(Graphene.Rect().init(x0 - 1, y, x1 - x0 + 2, height), 3)
                snapshot.append_border(rect, [1.5] * 4, [color] * 4)
                if not it.forward_line():
                    break

from .. import compat
from .. import markdown as md
from .. import textformats as tf
from ..compat import shortcut_label
from ..utils import format_size
from .prompts import alert, show_error

MAX_SIZE = 50 * 1024 * 1024
MAX_IMAGE_SIZE = 20 * 1024 * 1024
_open_editors: dict[tuple, "EditorWindow"] = {}
_font_css: Gtk.CssProvider | None = None
_window_ids = itertools.count(1)

TEXT, SPLIT, VIEW = "text", "split", "view"
# What the structured side is called, and how a kind opens the first time.
VIEW_NAMES = {tf.MARKDOWN: "Preview", tf.CSV: "Table", tf.TSV: "Table"}
DEFAULT_MODES = {tf.MARKDOWN: SPLIT, tf.CSV: VIEW, tf.TSV: VIEW}
VALIDATED = {tf.JSON, tf.JSONL, tf.XML, tf.YAML, tf.TOML}
ZOOM_STEPS = (0.5, 0.6, 0.7, 0.8, 0.9, 1.0, 1.1, 1.25, 1.4, 1.6, 1.8, 2.0, 2.4, 3.0)
EOL_NAMES = {"\n": "LF", "\r\n": "CRLF", "\r": "CR"}


def _css_families(names) -> str:
    return ", ".join('"%s"' % name.replace('"', "") for name in names)


def _set_editor_font(font: Pango.FontDescription):
    """One display-wide provider styles every editor view."""
    global _font_css
    family = font.get_family() or "monospace"
    size = font.get_size() / Pango.SCALE if font.get_size() else 11
    # The default "Monospace" means the platform's fonts for code; a font
    # picked in the preferences is used as it is.
    families = compat.CODE_FONTS if family.lower() == "monospace" else (family,)
    if _font_css is None:
        _font_css = Gtk.CssProvider()
        Gtk.StyleContext.add_provider_for_display(Gdk.Display.get_default(), _font_css,
                                                  Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION + 1)
    css = f"textview.source-view {{ font-family: {_css_families(families)}; font-size: {size}pt; }}"
    if compat.CODE_FONTS != ("monospace",):
        # the preview's code blocks, the outline and the table: the same fonts
        css += (f"\n.md-code-view, .md-code .monospace, .outline-badge, .outline-value, .data-table .table-cell "
                f"{{ font-family: {_css_families(compat.CODE_FONTS)}; }}")
    _font_css.load_from_string(css)


def unsaved_editors(page=None) -> list["EditorWindow"]:
    return [w for w in _open_editors.values()
            if w.buffer.get_modified() and (page is None or w.page is page)]


def close_editors(page=None):
    """Close editor windows without asking (their changes are lost)."""
    for win in list(_open_editors.values()):
        if page is None or win.page is page:
            win.force_close()


def open_editor(page, pane, info):
    key = (id(page), pane.is_local, info.path)
    existing = _open_editors.get(key)
    if existing is not None:
        existing.present()
        return
    if info.size > MAX_SIZE:
        show_error(page.window, "File Too Large",
                   f"{info.name} is {format_size(info.size)}. Use Open With Default App instead.")
        return
    backend = page._backend_for(pane)

    def load(fs):
        reader = fs.open_read(info.path)
        try:
            chunks = []
            while chunk := reader.read(256 * 1024):
                chunks.append(chunk)
        finally:
            reader.close()
        return b"".join(chunks)

    def loaded(data):
        if _binary(data):
            def resp(rid):
                if rid == "edit":
                    _show(data)
                elif rid == "open":
                    page.open_external(pane, info)
            alert(page.window, "Not a Text File", f"“{info.name}” looks like a binary file. Open it with its "
                  "default app, or edit it as text anyway?",
                  responses=(("cancel", "_Cancel"), ("edit", "_Edit Anyway"), ("open", "_Open With Default App")),
                  close="cancel", default="open", suggested="open", callback=resp)
            return
        _show(data)

    def _show(data):
        if key in _open_editors:            # opened twice while loading
            _open_editors[key].present()
            return
        win = EditorWindow(page, pane, info, data, backend)
        _open_editors[key] = win
        win.connect("close-request", lambda *_a: (_open_editors.pop(key, None), False)[1])
        win.present()

    backend.run(load, loaded, lambda exc: show_error(page.window, f"Cannot Open {info.name}", exc))


def _binary(data: bytes) -> bool:
    head = data[:8192]
    if head[:2] in (b"\xff\xfe", b"\xfe\xff"):
        return False                        # UTF-16 text has NULs
    return b"\0" in head


# Structured files recognized from their content (no extension, .conf, …).
_KIND_LANGUAGES = {tf.MARKDOWN: "markdown", tf.JSON: "json", tf.JSONL: "json", tf.XML: "xml", tf.YAML: "yaml",
                   tf.TOML: "toml", tf.INI: "ini", tf.CSV: "csv"}


def guess_language(name: str, data: bytes, text: str):
    """The highlighting for a file: from its name and content type, else
    from its name alone (Windows has no content type for many text files),
    else from what its content is."""
    lm = GtkSource.LanguageManager.get_default()
    ctype, _u = Gio.content_type_guess(name, data[:4096])
    language = lm.guess_language(name, ctype) or lm.guess_language(name, None)
    if language is None and name.lower().split(".")[0] in ("makefile", "gnumakefile"):
        language = lm.get_language("makefile")     # its "[Mm]akefile" glob never matches a name
    if language is None:
        kind = tf.kind_for(name, text[:65536])
        if kind in _KIND_LANGUAGES:
            language = lm.get_language(_KIND_LANGUAGES[kind])
    return language


def _decode(data: bytes) -> tuple[str, str]:
    for enc in ("utf-16", "utf-8") if data[:2] in (b"\xff\xfe", b"\xfe\xff") else ("utf-8",):
        try:
            return data.decode(enc), enc
        except UnicodeDecodeError:
            continue
    return data.decode("latin-1"), "latin-1"


def _newline(text: str) -> str:
    crlf = text.count("\r\n")
    lf = text.count("\n") - crlf
    cr = text.count("\r") - crlf
    if crlf > lf and crlf >= cr:
        return "\r\n"
    if cr > lf and cr > crlf:
        return "\r"
    return "\n"


def _menu_item(label, action, accel=None):
    item = Gio.MenuItem.new(label, action)
    if accel:
        item.set_attribute_value("accel", GLib.Variant.new_string(accel))
    return item


class EditorWindow(Adw.ApplicationWindow):
    def __init__(self, page, pane, info, data: bytes, backend):
        super().__init__(application=page.window.get_application())
        self.page = page
        self.pane = pane
        self.info = info
        self.backend = backend
        self.settings = page.settings
        self._id = next(_window_ids)
        self.add_css_class(f"editor-window-{self._id}")
        text, self.encoding = _decode(data)
        self.has_bom = text.startswith("﻿")
        if self.has_bom:
            text = text[1:]
        self.newline = _newline(text)
        if "\r" in text:
            text = text.replace("\r\n", "\n").replace("\r", "\n")
        self._version = 0
        self._applied = -1                  # the version the structured side shows
        self._structure_timer = 0
        self._sync_lock = False
        self._zoom = 1.0
        self._zoom_css: Gtk.CssProvider | None = None
        self._closing = False

        # ---- text
        if GtkSource is not None:
            self.buffer = GtkSource.Buffer(highlight_matching_brackets=True)
            self.view = SourceView(buffer=self.buffer, show_line_numbers=True, highlight_current_line=True,
                                   auto_indent=True, smart_backspace=True, monospace=True,
                                   indent_on_tab=True, show_right_margin=False)
            self.view.set_smart_home_end(GtkSource.SmartHomeEndType.BEFORE)
            self.language = guess_language(info.name, data, text)
            if self.language is not None:
                self.buffer.set_language(self.language)
            self._apply_scheme()
            self._dark_handler = Adw.StyleManager.get_default().connect("notify::dark",
                                                                        lambda *_a: self._apply_scheme())
            self.search_settings = GtkSource.SearchSettings(wrap_around=True, case_sensitive=False)
            self.search_context = GtkSource.SearchContext(buffer=self.buffer, settings=self.search_settings)
            self.search_context.connect("notify::occurrences-count", lambda *_a: self._update_count())
            self.buffer.begin_irreversible_action()
            self.buffer.set_text(text)
            self.buffer.end_irreversible_action()
        else:
            self.buffer = Gtk.TextBuffer()
            self.view = Gtk.TextView(buffer=self.buffer, monospace=True)
            self.language = None
            self.search_context = None
            self._dark_handler = 0
            self.buffer.set_text(text)
        self._match_marks: tuple[Gtk.TextMark, Gtk.TextMark] | None = None
        self.view.add_css_class("source-view")
        self.view.set_top_margin(6)
        self.view.set_bottom_margin(6)
        self.view.set_left_margin(6)
        spaces, width = tf.detect_indent(text)
        if spaces is None:
            lang_id = self.language.get_id() if self.language else ""
            spaces = lang_id not in ("makefile", "go")
            width = 2 if lang_id in ("yaml", "markdown", "html", "xml", "json", "ruby") else None
        self._indent_spaces = spaces
        self._indent_width = width
        self._apply_settings()
        self.buffer.set_modified(False)
        self.buffer.place_cursor(self.buffer.get_start_iter())
        self.buffer.connect("changed", self._on_buffer_changed)
        self.buffer.connect("modified-changed", lambda *_a: self._update_title())
        self.buffer.connect("notify::cursor-position", lambda *_a: self._update_status())
        self.buffer.connect("mark-set", self._on_mark_set)

        # ---- what kind of file
        self.kind = None if len(text) > tf.MAX_STRUCTURE_SIZE else (
            tf.kind_for(info.name, text) or tf.kind_for_language(self.language.get_id() if self.language else None))
        modes = self.settings["editor_view_modes"] or {}
        self.mode = modes.get(self.kind, DEFAULT_MODES.get(self.kind, SPLIT)) if self.kind else TEXT
        self.structure: Gtk.Widget | None = None
        self.delimiter = None

        self.set_default_size(*((1240, 760) if self.kind else (920, 680)))

        # ---- window
        toolbar = Adw.ToolbarView()
        header = Adw.HeaderBar()
        folder = posixpath.dirname(info.path)
        self.title_widget = Adw.WindowTitle(title=info.name,     # a local folder as the system writes it
                                            subtitle=compat.to_native(folder) if pane.is_local
                                            else f"{page.title}:{folder}")
        header.set_title_widget(self.title_widget)
        self.save_btn = Gtk.Button(label="_Save", use_underline=True, tooltip_text=shortcut_label("Save (Ctrl+S)"))
        self.save_btn.add_css_class("suggested-action")
        self.save_btn.connect("clicked", lambda *_a: self.save())
        header.pack_start(self.save_btn)
        self.modes_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL)
        self.modes_box.add_css_class("linked")
        self.mode_buttons = {}
        for mode, label, key in ((TEXT, "Text", "1"), (SPLIT, "Split", "2"), (VIEW, "Preview", "3")):
            btn = Gtk.ToggleButton(label=label, action_name="editor.mode",
                                   action_target=GLib.Variant.new_string(mode))
            btn.set_tooltip_text(shortcut_label(f"Ctrl+{key}"))
            self.modes_box.append(btn)
            self.mode_buttons[mode] = btn
        header.pack_start(self.modes_box)
        self.menu_btn = Gtk.MenuButton(icon_name="view-more-symbolic", tooltip_text="Menu")
        header.pack_end(self.menu_btn)
        self.search_btn = Gtk.ToggleButton(icon_name="edit-find-symbolic",
                                           tooltip_text=shortcut_label("Find (Ctrl+F) and Replace (Ctrl+H)"))
        header.pack_end(self.search_btn)
        toolbar.add_top_bar(header)

        self.editor_scroller = Gtk.ScrolledWindow(child=self.view, vexpand=True, hexpand=True)
        self.editor_scroller.get_vadjustment().connect("value-changed", self._on_editor_scrolled)
        self.text_side = Gtk.Overlay(child=self.editor_scroller)       # the find box floats over the text
        self.text_side.add_overlay(self._build_find_box())
        self.paned = Gtk.Paned(orientation=Gtk.Orientation.HORIZONTAL, wide_handle=True,
                               resize_start_child=True, resize_end_child=True,
                               shrink_start_child=False, shrink_end_child=False)
        self.paned.set_start_child(self.text_side)
        self.paned.connect("notify::max-position", self._on_paned_size)
        self._paned_centered = False
        self.toasts = Adw.ToastOverlay(child=self.paned)
        toolbar.set_content(self.toasts)
        toolbar.add_bottom_bar(self._build_status_bar())
        self.set_content(toolbar)

        self._install_actions()
        self._build_menu()
        self._setup_kind()
        self._settings_cb = lambda k, _v: self._apply_settings() if k.startswith("editor_") and \
            k != "editor_view_modes" else None
        self.settings.connect(self._settings_cb)
        self.connect("close-request", self._on_close_request)
        self._update_title()
        self._update_status()
        self.view.grab_focus()

    # ================================================================== setup
    def _build_find_box(self):
        """VS Code's find box: over the top right of the text, the replace
        row behind the ▸ on its left (Ctrl+H opens it), the options in the
        field.  Enter / Shift+Enter: next / previous match; in the replace
        field Enter replaces one, Ctrl+Alt+Enter all; Alt+C, W, R: options."""
        self.search_entry = Gtk.Entry(placeholder_text="Find", has_frame=False, hexpand=True, width_chars=18)
        self.replace_entry = Gtk.Entry(placeholder_text="Replace", has_frame=False, hexpand=True, width_chars=18)
        self.case_btn = Gtk.ToggleButton(label="Aa", tooltip_text="Match Case (Alt+C)")
        self.word_btn = Gtk.ToggleButton(label="ab", tooltip_text="Match Whole Word (Alt+W)")
        self.regex_btn = Gtk.ToggleButton(label=".*", tooltip_text="Use Regular Expression (Alt+R)")
        self.find_field = Gtk.Box()
        self.find_field.add_css_class("find-field")
        self.find_field.append(self.search_entry)
        for b in (self.case_btn, self.word_btn, self.regex_btn):
            for cls in ("flat", "find-option"):
                b.add_css_class(cls)
            b.set_focus_on_click(False)
            b.set_valign(Gtk.Align.CENTER)
            b.connect("toggled", lambda *_a: self._on_search_options())
            self.find_field.append(b)
        replace_field = Gtk.Box()
        replace_field.add_css_class("find-field")
        replace_field.append(self.replace_entry)
        self.count_label = Gtk.Label(width_chars=9, xalign=0)
        for cls in ("find-count", "caption", "numeric", "dim-label"):
            self.count_label.add_css_class(cls)

        def button(tip, callback, icon=None, label=None):
            b = Gtk.Button(**({"icon_name": icon} if icon else {"label": label}), tooltip_text=shortcut_label(tip),
                           valign=Gtk.Align.CENTER, focus_on_click=False)
            b.add_css_class("flat")
            b.connect("clicked", lambda *_a: callback())
            return b
        nav = Gtk.Box()
        nav.append(button("Previous Match (Shift+Enter)", lambda: self._find(forward=False), icon="go-up-symbolic"))
        nav.append(button("Next Match (Enter)", lambda: self._find(forward=True), icon="go-down-symbolic"))
        nav.append(button("Close (Escape)", self._close_find, icon="window-close-symbolic"))
        actions = Gtk.Box(spacing=2)
        actions.append(button("Replace (Enter)", lambda: self._replace(all_=False), label="Replace"))
        actions.append(button("Replace All (Ctrl+Alt+Enter)", lambda: self._replace(all_=True), label="All"))
        self.replace_toggle = Gtk.ToggleButton(icon_name="pan-end-symbolic", focus_on_click=False,
                                               tooltip_text=shortcut_label("Toggle Replace (Ctrl+H)"))
        for cls in ("flat", "find-toggle"):
            self.replace_toggle.add_css_class(cls)
        self._replace_row = (replace_field, actions)

        box = Gtk.Grid(column_spacing=4, row_spacing=4)
        box.add_css_class("find-box")
        box.attach(self.replace_toggle, 0, 0, 1, 2)
        box.attach(self.find_field, 1, 0, 1, 1)
        box.attach(self.count_label, 2, 0, 1, 1)
        box.attach(nav, 3, 0, 1, 1)
        box.attach(replace_field, 1, 1, 1, 1)
        box.attach(actions, 2, 1, 2, 1)
        self.replace_toggle.connect("toggled", self._on_replace_toggled)
        self._on_replace_toggled(self.replace_toggle)

        def flip(b):
            b.set_active(not b.get_active())
        keys = Gtk.ShortcutController()             # anywhere in the box
        for trigger, callback in (("<Alt>c", lambda: flip(self.case_btn)), ("<Alt>w", lambda: flip(self.word_btn)),
                                  ("<Alt>r", lambda: flip(self.regex_btn)),
                                  ("<Primary><Alt>Return|<Primary><Alt>KP_Enter",
                                   lambda: self._replace(all_=True) if self.replace_toggle.get_active() else None)):
            keys.add_shortcut(Gtk.Shortcut(trigger=Gtk.ShortcutTrigger.parse_string(trigger),
                                           action=Gtk.CallbackAction.new(_handled(callback))))
        box.add_controller(keys)

        self.find_revealer = Gtk.Revealer(child=box, transition_type=Gtk.RevealerTransitionType.SLIDE_DOWN,
                                          transition_duration=120, halign=Gtk.Align.END, valign=Gtk.Align.START,
                                          margin_end=18)
        self.search_btn.bind_property("active", self.find_revealer, "reveal-child",
                                      GObject.BindingFlags.BIDIRECTIONAL)
        self.find_revealer.connect("notify::reveal-child", self._on_find_revealed)
        self.search_entry.connect("changed", self._on_search_changed)
        self.search_entry.connect("activate", lambda *_a: self._find(forward=True))
        self.replace_entry.connect("activate", lambda *_a: self._replace(all_=False))
        for entry in (self.search_entry, self.replace_entry):
            keys = Gtk.EventControllerKey()
            keys.connect("key-pressed", self._on_search_key)
            entry.add_controller(keys)
        return self.find_revealer

    def _build_status_bar(self):
        bar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=2)
        bar.add_css_class("editor-status")
        self.check_btn = Gtk.Button(visible=False, has_frame=False)
        self.check_btn.add_css_class("status-check")
        check_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        self.check_icon = Gtk.Image()
        self.check_label = Gtk.Label(ellipsize=Pango.EllipsizeMode.END, xalign=0)
        check_box.append(self.check_icon)
        check_box.append(self.check_label)
        self.check_btn.set_child(check_box)
        self.check_btn.connect("clicked", lambda *_a: self._goto_error())
        self._error: tf.ParseError | None = None
        bar.append(self.check_btn)
        bar.append(Gtk.Box(hexpand=True))

        self.pos_btn = Gtk.MenuButton(has_frame=False, tooltip_text=shortcut_label("Go to line (Ctrl+G)"))
        self.pos_label = Gtk.Label()
        self.pos_label.add_css_class("numeric")
        self.pos_btn.set_child(self.pos_label)
        self.pos_btn.set_popover(self._build_goto_popover())
        bar.append(self.pos_btn)

        self.indent_btn = Gtk.MenuButton(has_frame=False, tooltip_text="Indentation")
        indent_menu = Gio.Menu()
        kinds = Gio.Menu()
        kinds.append("Indent with Spaces", "editor.indent-spaces")
        indent_menu.append_section(None, kinds)
        widths = Gio.Menu()
        for w in (2, 3, 4, 8):
            widths.append(f"Width {w}", f"editor.indent-width::{w}")
        indent_menu.append_section(None, widths)
        self.indent_btn.set_menu_model(indent_menu)
        bar.append(self.indent_btn)

        self.eol_btn = Gtk.MenuButton(has_frame=False, tooltip_text="Line endings")
        eol_menu = Gio.Menu()
        eol_menu.append("LF (Linux, macOS)", "editor.eol::LF")
        eol_menu.append("CRLF (Windows)", "editor.eol::CRLF")
        eol_menu.append("CR (classic Mac)", "editor.eol::CR")
        self.eol_btn.set_menu_model(eol_menu)
        bar.append(self.eol_btn)

        self.enc_label = Gtk.Label()
        self.enc_label.add_css_class("status-item")
        bar.append(self.enc_label)

        self.lang_btn = Gtk.MenuButton(has_frame=False, tooltip_text="Highlighting mode")
        self.lang_btn.set_popover(self._build_language_popover())
        bar.append(self.lang_btn)
        for w in (self.pos_btn, self.indent_btn, self.eol_btn, self.lang_btn):
            w.add_css_class("status-item")
        return bar

    def _build_goto_popover(self):
        popover = Gtk.Popover()
        box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        self.goto_entry = Gtk.Entry(placeholder_text="Line[:column]", width_chars=14)
        go = Gtk.Button(label="Go")
        go.add_css_class("suggested-action")
        box.append(self.goto_entry)
        box.append(go)
        popover.set_child(box)

        def jump(*_a):
            text = self.goto_entry.get_text().strip()
            parts = text.replace(",", ":").split(":")
            try:
                line = int(parts[0])
                col = int(parts[1]) if len(parts) > 1 and parts[1] else 1
            except ValueError:
                self.goto_entry.add_css_class("error")
                return
            self.goto_entry.remove_css_class("error")
            popover.popdown()
            last = self.buffer.get_line_count()
            if line < 0:
                line = last + line + 1
            self.goto(max(0, min(line, last) - 1), max(0, col - 1), focus=True)
        self.goto_entry.connect("activate", jump)
        go.connect("clicked", jump)
        popover.connect("show", lambda *_a: (self.goto_entry.set_text(""), self.goto_entry.grab_focus()))
        return popover

    def _build_language_popover(self):
        popover = Gtk.Popover()
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        search = Gtk.SearchEntry(placeholder_text="Find a language")
        box.append(search)
        self._languages = [("", "Plain Text")]
        if GtkSource is not None:
            lm = GtkSource.LanguageManager.get_default()
            langs = [lm.get_language(i) for i in lm.get_language_ids()]
            self._languages += sorted(((lang.get_id(), lang.get_name()) for lang in langs
                                       if lang is not None and not lang.get_hidden()), key=lambda t: t[1].lower())
        names = Gtk.StringList.new([name for _id, name in self._languages])
        flt = Gtk.StringFilter(expression=Gtk.PropertyExpression.new(Gtk.StringObject, None, "string"),
                               match_mode=Gtk.StringFilterMatchMode.SUBSTRING, ignore_case=True)
        filtered = Gtk.FilterListModel(model=names, filter=flt)
        selection = Gtk.SingleSelection(model=filtered, autoselect=False, can_unselect=True)
        factory = Gtk.SignalListItemFactory()
        factory.connect("setup", lambda _f, item: item.set_child(Gtk.Label(xalign=0)))
        factory.connect("bind", lambda _f, item: item.get_child().set_text(item.get_item().get_string()))
        listview = Gtk.ListView(model=selection, factory=factory, single_click_activate=True)
        listview.add_css_class("navigation-sidebar")
        scroller = Gtk.ScrolledWindow(child=listview, min_content_height=320, min_content_width=220,
                                      hscrollbar_policy=Gtk.PolicyType.NEVER)
        box.append(scroller)
        popover.set_child(box)

        def chosen(_view, position):
            name = filtered.get_item(position).get_string()
            lang_id = next(i for i, n in self._languages if n == name)
            popover.popdown()
            self.set_language(lang_id)
        listview.connect("activate", chosen)
        search.connect("search-changed", lambda e: flt.set_search(e.get_text()))
        search.connect("activate", lambda *_a: chosen(None, 0) if filtered.get_n_items() else None)
        popover.connect("show", lambda *_a: (search.set_text(""), search.grab_focus()))
        return popover

    def _build_menu(self):
        menu = Gio.Menu()
        tools = Gio.Menu()
        tools.append_item(_menu_item("Format Document", "editor.format", "<Primary><Shift>i"))
        tools.append_item(_menu_item("Minify JSON", "editor.minify"))
        tools.append_item(_menu_item("Go to Line…", "editor.goto", "<Primary>g"))
        tools.append_item(_menu_item("Toggle Comment", "editor.comment", "<Primary>slash"))
        menu.append_section(None, tools)
        view = Gio.Menu()
        view.append_item(_menu_item("Wrap Lines", "editor.wrap", "<Alt>z"))
        view.append_item(_menu_item("Zoom In", "editor.zoom-in", "<Primary>plus"))
        view.append_item(_menu_item("Zoom Out", "editor.zoom-out", "<Primary>minus"))
        view.append_item(_menu_item("Reset Zoom", "editor.zoom-reset", "<Primary>0"))
        menu.append_section(None, view)
        other = Gio.Menu()
        other.append_item(_menu_item("Reload from Server" if not self.pane.is_local else "Reload",
                                     "editor.reload", "<Primary>r"))
        other.append_item(_menu_item("Keyboard Shortcuts", "editor.shortcuts", "<Primary>question"))
        menu.append_section(None, other)
        self.menu_btn.set_menu_model(menu)

    def _install_actions(self):
        group = Gio.SimpleActionGroup()

        def add(name, callback):
            action = Gio.SimpleAction.new(name, None)
            action.connect("activate", lambda *_a: callback())
            group.add_action(action)
            return action

        wrap = Gio.SimpleAction.new_stateful("wrap", None, GLib.Variant.new_boolean(bool(self.settings["editor_wrap"])))
        wrap.connect("change-state", lambda a, v: (a.set_state(v), self.settings.__setitem__("editor_wrap",
                                                                                             v.get_boolean())))
        group.add_action(wrap)
        self._wrap_action = wrap
        add("save", self.save)
        add("reload", self.reload)
        self._format_action = add("format", lambda: self.format_document())
        self._minify_action = add("minify", lambda: self.format_document(minify=True))
        add("goto", lambda: self.pos_btn.popup())
        add("comment", self.toggle_comment)
        add("zoom-in", lambda: self.zoom(+1))
        add("zoom-out", lambda: self.zoom(-1))
        add("zoom-reset", lambda: self.zoom(0))
        add("shortcuts", self.show_shortcuts)
        mode = Gio.SimpleAction.new_stateful("mode", GLib.VariantType.new("s"), GLib.Variant.new_string(self.mode))
        mode.connect("change-state", lambda a, v: self.set_mode(v.get_string()))
        group.add_action(mode)
        self._mode_action = mode
        spaces = Gio.SimpleAction.new_stateful("indent-spaces", None, GLib.Variant.new_boolean(self._indent_spaces))
        spaces.connect("change-state", self._on_indent_spaces)
        group.add_action(spaces)
        width = Gio.SimpleAction.new_stateful("indent-width", GLib.VariantType.new("s"),
                                              GLib.Variant.new_string(str(self._effective_indent())))
        width.connect("change-state", self._on_indent_width)
        group.add_action(width)
        self._indent_width_action = width
        eol = Gio.SimpleAction.new_stateful("eol", GLib.VariantType.new("s"),
                                            GLib.Variant.new_string(EOL_NAMES[self.newline]))
        eol.connect("change-state", self._on_eol)
        group.add_action(eol)
        self.insert_action_group("editor", group)

        # Window-wide: also while typing in the find box.
        window_keys = Gtk.ShortcutController(propagation_phase=Gtk.PropagationPhase.CAPTURE)
        for trigger, callback in (
                ("<Primary>s", self.save),
                ("<Primary>f", self._start_search),
                ("<Primary>h", lambda: self._start_search(replace=True)),
                ("<Primary>g", lambda: self.pos_btn.popup()),
                ("<Primary>w", self.close),
                ("<Primary>r", self.reload),
                ("F3", lambda: self._find(True)),
                ("<Shift>F3", lambda: self._find(False)),
                ("<Primary><Shift>i", lambda: self.format_document()),
                ("<Primary>1", lambda: self.set_mode(TEXT)),
                ("<Primary>2", lambda: self.set_mode(SPLIT)),
                ("<Primary>3", lambda: self.set_mode(VIEW)),
                ("<Primary>plus|<Primary>equal|<Primary>KP_Add", lambda: self.zoom(+1)),
                ("<Primary>minus|<Primary>KP_Subtract", lambda: self.zoom(-1)),
                ("<Primary>0|<Primary>KP_0", lambda: self.zoom(0)),
                ("<Alt>z", lambda: self._wrap_action.change_state(
                    GLib.Variant.new_boolean(not self._wrap_action.get_state().get_boolean()))),
                ("<Primary>question|F1", self.show_shortcuts),
                ("<Primary>z", lambda: self._undo_elsewhere(redo=False)),
                ("<Primary><Shift>z|<Primary>y", lambda: self._undo_elsewhere(redo=True)),
        ):
            window_keys.add_shortcut(Gtk.Shortcut(trigger=Gtk.ShortcutTrigger.parse_string(trigger),
                                                  action=Gtk.CallbackAction.new(_handled(callback))))
        window_keys.add_shortcut(Gtk.Shortcut(trigger=Gtk.ShortcutTrigger.parse_string("Escape"),
                                              action=Gtk.CallbackAction.new(self._on_escape)))
        self.add_controller(window_keys)

        # In the text only: editing commands, before GtkSourceView's own keys.
        text_keys = Gtk.ShortcutController(propagation_phase=Gtk.PropagationPhase.CAPTURE)
        for trigger, callback in (
                ("<Primary>slash|<Primary>KP_Divide", self.toggle_comment),
                ("<Primary>d", self.duplicate),
                ("<Primary><Shift>k", self.delete_lines),
                ("<Primary>l", self.select_line),
                ("<Alt>Up", lambda: self.move_lines(False)),
                ("<Alt>Down", lambda: self.move_lines(True)),
                ("<Primary>bracketright", lambda: self.indent(True)),
                ("<Primary>bracketleft", lambda: self.indent(False)),
                ("<Primary>y", self._redo),
        ):
            text_keys.add_shortcut(Gtk.Shortcut(trigger=Gtk.ShortcutTrigger.parse_string(trigger),
                                                action=Gtk.CallbackAction.new(_handled(callback))))
        for trigger, before, after in (("<Primary>b", "**", "**"), ("<Primary>i", "*", "*"),
                                       ("<Primary>k", "[", "](https://)")):
            text_keys.add_shortcut(Gtk.Shortcut(
                trigger=Gtk.ShortcutTrigger.parse_string(trigger),
                action=Gtk.CallbackAction.new(lambda *_a, b=before, e=after: self._markdown_wrap(b, e))))
        self.view.add_controller(text_keys)

    # ================================================================== kinds and modes
    def _setup_kind(self):
        """Show the mode buttons and the structured side for this kind."""
        if self.structure is not None:
            self.paned.set_end_child(None)
            self.structure = None
        kind = self.kind
        self.modes_box.set_visible(kind is not None)
        self.mode_buttons[VIEW].set_label(VIEW_NAMES.get(kind, "Tree"))
        self._format_action.set_enabled(tf.can_format(kind))
        self._minify_action.set_enabled(kind == tf.JSON)
        if kind == tf.MARKDOWN:
            from .md_preview import MarkdownPreview
            self.structure = MarkdownPreview(base_dir=posixpath.dirname(self.info.path),
                                             open_link=self.open_link, toggle_task=self.toggle_task,
                                             load_image=self._load_image)
            self.structure.get_vadjustment().connect("value-changed", self._on_preview_scrolled)
        elif kind in (tf.CSV, tf.TSV):
            from .structure_view import TableView
            self.structure = TableView(self._edit_cell)
        elif kind is not None:
            from .structure_view import OutlineView
            self.structure = OutlineView(kind, self._on_node)
        if self.structure is not None:
            self.structure.add_css_class("structure-side")
            self.paned.set_end_child(self.structure)
        if kind is None:
            self.mode = TEXT
        self._apply_mode()
        self._applied = -1
        self._error = None
        self._update_check()
        if kind is not None:
            self._schedule_structure(0)

    def set_mode(self, mode: str, remember: bool = True):
        if self.kind is None or mode not in (TEXT, SPLIT, VIEW):
            return
        self.mode = mode
        if remember:
            modes = dict(self.settings["editor_view_modes"] or {})
            modes[self.kind] = mode
            self.settings["editor_view_modes"] = modes
        self._apply_mode()
        if mode != TEXT and self._applied != self._version:
            self._schedule_structure(0)
        if mode == VIEW and self.structure is not None:
            self.structure.grab_focus()
        elif mode != VIEW:
            self.view.grab_focus()

    def _apply_mode(self):
        mode = self.mode if self.kind is not None else TEXT
        self._mode_action.set_state(GLib.Variant.new_string(mode))
        self.text_side.set_visible(mode != VIEW)
        if self.structure is not None:
            self.structure.set_visible(mode != TEXT)
        if mode == SPLIT:
            self._center_paned()

    def _on_paned_size(self, *_a):
        if not self._paned_centered:
            self._center_paned()

    def _center_paned(self):
        width = self.paned.get_width()
        if width > 0:
            self.paned.set_position(width // 2)
            self._paned_centered = True

    def set_language(self, lang_id: str):
        if GtkSource is None:
            return
        lm = GtkSource.LanguageManager.get_default()
        self.language = lm.get_language(lang_id) if lang_id else None
        self.buffer.set_language(self.language)
        kind = tf.kind_for_language(lang_id)
        if self.buffer.get_char_count() > tf.MAX_STRUCTURE_SIZE:
            kind = None
        if kind != self.kind:
            self.kind = kind
            modes = self.settings["editor_view_modes"] or {}
            self.mode = modes.get(kind, DEFAULT_MODES.get(kind, SPLIT)) if kind else TEXT
            self._setup_kind()
        self._update_status()

    # ================================================================== structured side
    def _on_buffer_changed(self, *_a):
        self._version += 1
        if self.search_context is not None:
            self._mark_match(False)             # until the next Enter or F3
        if self.kind is not None:
            self._schedule_structure()

    def _schedule_structure(self, delay=None):
        if self.kind is None:
            return
        if self.mode == TEXT and self.kind not in VALIDATED:
            return                          # nothing to show or check until it is shown
        if delay is None:
            size = self.buffer.get_char_count()
            delay = 150 if size < 50_000 else 400 if size < 500_000 else 1000
        if self._structure_timer:
            GLib.source_remove(self._structure_timer)
        self._structure_timer = GLib.timeout_add(delay, self._refresh_structure)

    def _refresh_structure(self):
        self._structure_timer = 0
        if self._closing or self.kind is None:
            return False
        start, end = self.buffer.get_bounds()
        text = self.buffer.get_text(start, end, True)
        version, kind, name = self._version, self.kind, self.info.name
        delimiter = self.delimiter

        def work():
            try:
                if kind == tf.MARKDOWN:
                    result = (md.parse(text), text.split("\n"))
                elif kind in (tf.CSV, tf.TSV):
                    result = tf.parse_table(text, delimiter or tf.sniff_delimiter(text, kind))
                else:
                    result = tf.outline(kind, text, name)
            except Exception as exc:  # noqa: BLE001 - a parser bug must not break the editor
                import traceback
                traceback.print_exc()
                result = exc
            GLib.idle_add(self._structure_done, version, kind, result)
        threading.Thread(target=work, daemon=True, name="editor-structure").start()
        return False

    def _structure_done(self, version, kind, result):
        if self._closing or kind != self.kind or version < self._applied:
            return False
        self._applied = version
        if isinstance(result, Exception):
            return False
        if kind == tf.MARKDOWN:
            doc, lines = result
            self.structure.update(doc, lines)
            GLib.idle_add(lambda: (self._on_editor_scrolled(), False)[1])
        elif kind in (tf.CSV, tf.TSV):
            self.delimiter = result.delimiter
            self.structure.set_table(result)
        else:
            self.structure.set_outline(result)
            self._error = result.error
            self._update_check()
        return False

    def _update_check(self):
        kind = self.kind
        if kind not in VALIDATED or (kind == tf.YAML and self._error is None and not _has_yaml()):
            self.check_btn.set_visible(False)
            return
        self.check_btn.set_visible(True)
        name = tf.KIND_NAMES.get(kind, "")
        for cls in ("success", "error"):
            self.check_btn.remove_css_class(cls)
        if self._error is None:
            self.check_icon.set_from_icon_name("object-select-symbolic")
            self.check_label.set_text(f"Valid {name}")
            self.check_btn.set_tooltip_text(None)
            self.check_btn.add_css_class("success")
        else:
            self.check_icon.set_from_icon_name("dialog-warning-symbolic")
            self.check_label.set_text(str(self._error))
            self.check_btn.set_tooltip_text(f"{name}: {self._error}\nClick to go there")
            self.check_btn.add_css_class("error")

    def _goto_error(self):
        if self._error is not None:
            self.goto(self._error.line, self._error.col, focus=True)

    def _on_node(self, node: tf.Node, focus: bool):
        self.goto(node.line, node.col, focus=focus)

    def goto(self, line: int, col: int = 0, focus=False):
        if self.mode == VIEW and focus:
            self.set_mode(SPLIT)
        buf = self.buffer
        line = max(0, min(line, buf.get_line_count() - 1))
        ok, it = buf.get_iter_at_line(line)
        if not ok:
            return
        if col > 0:
            end = it.copy()
            if not end.ends_line():
                end.forward_to_line_end()
            it.set_line_offset(min(col, end.get_line_offset()))
        buf.place_cursor(it)
        self.view.scroll_to_mark(buf.get_insert(), 0.2, True, 0.0, 0.25)
        if focus:
            self.view.grab_focus()

    # ---- Markdown
    def open_link(self, href: str):
        parts = urlsplit(href)
        scheme = parts.scheme.lower()
        if scheme in ("http", "https", "mailto"):
            try:
                if compat.open_uri(href):
                    return
            except OSError as exc:
                self.toast(f"Could not open the link: {exc}")
                return
            Gtk.UriLauncher.new(href).launch(self, None, None)
            return
        if scheme or href.startswith("//"):
            self.toast("Only web and e-mail links are opened")
            return
        path = unquote(parts.path)
        if not path:
            return
        target = posixpath.normpath(path if path.startswith("/") else
                                    posixpath.join(posixpath.dirname(self.info.path), path))

        def done(info):
            if info.is_dir:
                self.toast(f"{info.name} is a folder")
            else:
                self.page.edit_file(self.pane, info)
        self.backend.run(lambda fs: fs.stat(target), done,
                         lambda exc: self.toast(f"Cannot open {path}: {exc}"))

    def toggle_task(self, line: int, ticked: bool):
        buf = self.buffer
        ok, start = buf.get_iter_at_line(line)
        if not ok:
            return
        end = start.copy()
        if not end.ends_line():
            end.forward_to_line_end()
        text = buf.get_text(start, end, True)
        m = re.match(r"^(\s*(?:>\s*)*(?:[-+*]|\d+[.)])\s+)\[([ xX])\]", text)
        if not m:
            return
        at = buf.get_iter_at_line_offset(line, m.end(1) + 1)[1]
        after = at.copy()
        after.forward_char()
        buf.begin_user_action()
        buf.delete(at, after)
        buf.insert(buf.get_iter_at_line_offset(line, m.end(1) + 1)[1], "x" if ticked else " ")
        buf.end_user_action()

    def _load_image(self, path, callback):
        def job(fs):
            info = fs.stat(path)
            if info.is_dir or info.size > MAX_IMAGE_SIZE:
                return None
            reader = fs.open_read(path)
            try:
                chunks = []
                while chunk := reader.read(256 * 1024):
                    chunks.append(chunk)
            finally:
                reader.close()
            return b"".join(chunks)
        self.backend.run(job, callback, lambda _exc: callback(None))

    def _markdown_wrap(self, before, after):
        if self.kind != tf.MARKDOWN:
            return False
        buf = self.buffer
        buf.begin_user_action()
        sel = buf.get_selection_bounds()
        if sel:
            start_mark = buf.create_mark(None, sel[0], True)
            end_mark = buf.create_mark(None, sel[1], False)
            buf.insert(buf.get_iter_at_mark(end_mark), after)
            buf.insert(buf.get_iter_at_mark(start_mark), before)
            buf.delete_mark(start_mark)
            buf.delete_mark(end_mark)
        else:
            it = buf.get_iter_at_mark(buf.get_insert())
            buf.insert(it, before + after)
            it = buf.get_iter_at_mark(buf.get_insert())
            it.backward_chars(len(after))
            buf.place_cursor(it)
        buf.end_user_action()
        return True

    def _on_editor_scrolled(self, *_a):
        if self.kind != tf.MARKDOWN or self.mode != SPLIT or self._sync_lock or self.structure is None:
            return
        adj = self.editor_scroller.get_vadjustment()
        preview_adj = self.structure.get_vadjustment()
        self._sync_lock = True
        try:
            if adj.get_value() <= 0:
                preview_adj.set_value(0)
            elif adj.get_value() >= adj.get_upper() - adj.get_page_size() - 1:
                preview_adj.set_value(preview_adj.get_upper() - preview_adj.get_page_size())
            else:
                it, top = self.view.get_line_at_y(int(adj.get_value()))
                y, height = self.view.get_line_yrange(it)
                frac = (adj.get_value() - y) / height if height else 0.0
                self.structure.scroll_to_line(it.get_line() + frac)
        finally:
            self._sync_lock = False

    def _on_preview_scrolled(self, adj):
        if self.mode != SPLIT or self._sync_lock or self.structure is None:
            return
        line = self.structure.line_at_top()
        if line is None:
            return
        editor_adj = self.editor_scroller.get_vadjustment()
        self._sync_lock = True
        try:
            if adj.get_value() <= 0:
                editor_adj.set_value(0)
            elif adj.get_value() >= adj.get_upper() - adj.get_page_size() - 1:
                editor_adj.set_value(editor_adj.get_upper() - editor_adj.get_page_size())
            else:
                ok, it = self.buffer.get_iter_at_line(int(line))
                if ok:
                    y, height = self.view.get_line_yrange(it)
                    editor_adj.set_value(y + (line - int(line)) * height)
        finally:
            self._sync_lock = False

    # ---- CSV
    def _edit_cell(self, row_index: int, column: int, value: str, old: str):
        table = self.structure.table if self.structure is not None else None
        if table is None:
            return
        buf = self.buffer
        if self._applied != self._version:      # the text changed since the table was made
            start, end = buf.get_bounds()
            table = tf.parse_table(buf.get_text(start, end, True), table.delimiter)
        if row_index >= len(table.row_lines) or \
                (table.rows[row_index][column] if column < len(table.rows[row_index]) else "") != old:
            self.toast("The table has changed: edit the cell again")
            self._schedule_structure(0)
            return
        delim = table.delimiter
        ok, row_start = buf.get_iter_at_line(table.row_lines[row_index])
        if not ok:
            return
        if row_index + 1 < len(table.row_lines):
            ok, row_end = buf.get_iter_at_line(table.row_lines[row_index + 1])
        else:
            row_end = buf.get_end_iter()
        record = buf.get_text(row_start, row_end, True)
        quoted = tf.quote_cell(value, delim)
        base = row_start.get_offset()
        span = tf.cell_span(record, delim, column)
        buf.begin_user_action()
        if span is not None:
            s = buf.get_iter_at_offset(base + span[0])
            e = buf.get_iter_at_offset(base + span[1])
            buf.delete(s, e)
            buf.insert(buf.get_iter_at_offset(base + span[0]), quoted)
        else:
            end = tf.record_end(record, delim)
            fields = len(table.rows[row_index])
            buf.insert(buf.get_iter_at_offset(base + end), delim * (column - fields + 1) + quoted)
        buf.end_user_action()
        self._schedule_structure(0)

    # ================================================================== editing commands
    def _line_range(self):
        buf = self.buffer
        sel = buf.get_selection_bounds()
        if sel:
            start, end = sel
            if end.starts_line() and end.get_line() > start.get_line():
                end.backward_char()         # a selection ending at a line start leaves that line out
        else:
            start = end = buf.get_iter_at_mark(buf.get_insert())
        return start.get_line(), end.get_line()

    def toggle_comment(self):
        lang = self.language
        line_start = lang.get_metadata("line-comment-start") if lang else None
        block_start = lang.get_metadata("block-comment-start") if lang else None
        block_end = lang.get_metadata("block-comment-end") if lang else None
        if not line_start and self.kind == tf.JSON and tf.lenient_json(self.info.name):
            line_start = "//"                   # JSON with comments (tsconfig.json, VS Code settings)
        if not line_start and not (block_start and block_end):
            self.toast("This language has no comments")
            return
        buf = self.buffer
        first, last = self._line_range()
        lines = []
        for n in range(first, last + 1):
            ok, s = buf.get_iter_at_line(n)
            e = s.copy()
            if not e.ends_line():
                e.forward_to_line_end()
            lines.append(buf.get_text(s, e, True))
        buf.begin_user_action()
        if line_start:
            content = [t for t in lines if t.strip()]
            commented = content and all(t.lstrip().startswith(line_start) for t in content)
            column = min((len(t) - len(t.lstrip()) for t in content), default=0)
            for n, text in zip(range(first, last + 1), lines):
                if not text.strip():
                    continue
                if commented:
                    at = len(text) - len(text.lstrip())
                    width = len(line_start) + (1 if text[at + len(line_start):at + len(line_start) + 1] == " "
                                               else 0)
                    s = buf.get_iter_at_line_offset(n, at)[1]
                    e = buf.get_iter_at_line_offset(n, at + width)[1]
                    buf.delete(s, e)
                else:
                    buf.insert(buf.get_iter_at_line_offset(n, column)[1], line_start + " ")
        else:
            whole = "\n".join(lines)
            stripped = whole.strip()
            if stripped.startswith(block_start) and stripped.endswith(block_end):
                inner = stripped[len(block_start):len(stripped) - len(block_end)]
                if inner.startswith(" ") and inner.endswith(" "):
                    inner = inner[1:-1]
                lead = whole[:len(whole) - len(whole.lstrip())]
                trail = whole[len(whole.rstrip()):]
                new = lead + inner + trail
            else:
                lead = whole[:len(whole) - len(whole.lstrip())]
                new = lead + f"{block_start} {whole.strip()} {block_end}" + whole[len(whole.rstrip()):]
            s = buf.get_iter_at_line(first)[1]
            e = buf.get_iter_at_line(last)[1]
            if not e.ends_line():
                e.forward_to_line_end()
            buf.delete(s, e)
            buf.insert(buf.get_iter_at_line(first)[1], new)
        buf.end_user_action()

    def duplicate(self):
        buf = self.buffer
        buf.begin_user_action()
        sel = buf.get_selection_bounds()
        if sel:
            text = buf.get_text(sel[0], sel[1], True)
            end_offset = sel[1].get_offset()
            buf.insert(buf.get_iter_at_offset(end_offset), text)
            buf.select_range(buf.get_iter_at_offset(end_offset),
                             buf.get_iter_at_offset(end_offset + len(text)))
        else:
            cursor = buf.get_iter_at_mark(buf.get_insert())
            line, col = cursor.get_line(), cursor.get_line_offset()
            s = buf.get_iter_at_line(line)[1]
            e = s.copy()
            if not e.ends_line():
                e.forward_to_line_end()
            text = buf.get_text(s, e, True)
            buf.insert(e, "\n" + text)
            buf.place_cursor(buf.get_iter_at_line_offset(line + 1, col)[1])
        buf.end_user_action()

    def delete_lines(self):
        buf = self.buffer
        first, last = self._line_range()
        s = buf.get_iter_at_line(first)[1]
        e = buf.get_iter_at_line(last)[1]
        if not e.forward_line():                # the last line: take the line break before it
            e = buf.get_end_iter()
            if first > 0:
                s.backward_char()
        buf.begin_user_action()
        buf.delete(s, e)
        buf.end_user_action()

    def select_line(self):
        """Select the line; again, the next one too."""
        buf = self.buffer
        sel = buf.get_selection_bounds()
        if sel:
            start, end = sel
        else:
            start = end = buf.get_iter_at_mark(buf.get_insert())
        start = buf.get_iter_at_line(start.get_line())[1]
        if not (sel and end.starts_line()):
            end = buf.get_iter_at_line(end.get_line())[1]
        end.forward_line()
        buf.select_range(end, start)

    def move_lines(self, down: bool):
        if GtkSource is not None:
            self.view.emit("move-lines", down)

    def indent(self, more: bool):
        if GtkSource is None:
            return
        buf = self.buffer
        sel = buf.get_selection_bounds()
        if sel:
            start, end = sel
        else:
            start = end = buf.get_iter_at_mark(buf.get_insert())
        if more:
            self.view.indent_lines(start, end)
        else:
            self.view.unindent_lines(start, end)

    def _redo(self):
        if self.buffer.get_can_redo():
            self.buffer.redo()

    def _undo_elsewhere(self, redo: bool) -> bool:
        """Ctrl+Z, Ctrl+Y and Ctrl+Shift+Z where the focus is not in the text
        nor in a field, which have their own: the table, the preview, a
        button.  Their changes (a cell, a task box) are the text's."""
        focus = self.get_focus()
        if isinstance(focus, (Gtk.Editable, Gtk.TextView)) or self.get_visible_dialog() is not None:
            return False
        if redo:
            self._redo()
        elif self.buffer.get_can_undo():
            self.buffer.undo()
        return True

    def format_document(self, minify=False):
        if not tf.can_format(self.kind) or (minify and self.kind != tf.JSON):
            self.toast("This kind of file cannot be formatted")
            return
        start, end = self.buffer.get_bounds()
        text = self.buffer.get_text(start, end, True)
        indent = "\t" if not self._indent_spaces else self._effective_indent()
        try:
            new = tf.minify_json(text, tf.lenient_json(self.info.name)) if minify else \
                tf.format_text(self.kind, text, indent, self.info.name)
        except ValueError as exc:
            self.toast(f"Cannot format: {exc}")
            return
        if new == text:
            self.toast("Already formatted")
            return
        cursor_line = self.buffer.get_iter_at_mark(self.buffer.get_insert()).get_line()
        self.buffer.begin_user_action()
        self.buffer.delete(start, end)
        self.buffer.insert(self.buffer.get_start_iter(), new)
        self.buffer.end_user_action()
        self.goto(min(cursor_line, self.buffer.get_line_count() - 1))

    def zoom(self, step: int):
        if step == 0:
            self._zoom = 1.0
        else:
            steps = [z for z in ZOOM_STEPS if (z > self._zoom + 0.01 if step > 0 else z < self._zoom - 0.01)]
            if steps:
                self._zoom = steps[0] if step > 0 else steps[-1]
        self._apply_zoom()
        self.toast(f"Zoom {round(self._zoom * 100)}%", timeout=1)

    def _apply_zoom(self):
        if self._zoom_css is None:
            self._zoom_css = Gtk.CssProvider()
            Gtk.StyleContext.add_provider_for_display(Gdk.Display.get_default(), self._zoom_css,
                                                      Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION + 2)
        font = Pango.FontDescription.from_string(self.settings["editor_font"] or "Monospace 11")
        size = (font.get_size() / Pango.SCALE if font.get_size() else 11) * self._zoom
        sel = f".editor-window-{self._id}"
        self._zoom_css.load_from_string(
            f"{sel} textview.source-view {{ font-size: {size:.1f}pt; }}\n"
            f"{sel} .md-preview, {sel} .outline-list, {sel} .data-table {{ font-size: {self._zoom * 100:.0f}%; }}")

    def show_shortcuts(self):
        from .shortcuts import EDITOR_GROUPS, ShortcutsDialog
        ShortcutsDialog(EDITOR_GROUPS, title="Editor Shortcuts").present(self)

    # ================================================================== settings
    def _effective_indent(self) -> int:
        return self._indent_width or int(self.settings["editor_tab_width"] or 4)

    def _on_indent_spaces(self, action, value):
        action.set_state(value)
        self._indent_spaces = value.get_boolean()
        self._apply_settings()

    def _on_indent_width(self, action, value):
        action.set_state(value)
        self._indent_width = int(value.get_string())
        self._apply_settings()

    def _on_eol(self, action, value):
        action.set_state(value)
        new = {v: k for k, v in EOL_NAMES.items()}[value.get_string()]
        if new != self.newline:
            self.newline = new
            self.buffer.set_modified(True)      # saving writes the new line endings
            self._update_status()

    def _apply_scheme(self):
        if GtkSource is None:
            return
        from .md_preview import style_scheme
        scheme = style_scheme()
        if scheme is not None:
            self.buffer.set_style_scheme(scheme)

    def _apply_settings(self):
        s = self.settings
        font = Pango.FontDescription.from_string(s["editor_font"] or "Monospace 11")
        _set_editor_font(font)
        self.view.set_wrap_mode(Gtk.WrapMode.WORD_CHAR if s["editor_wrap"] else Gtk.WrapMode.NONE)
        if GtkSource is not None:
            tab = int(s["editor_tab_width"] or 4)
            self.view.set_tab_width(self._indent_width if self._indent_spaces is False and self._indent_width
                                    else tab)
            self.view.set_insert_spaces_instead_of_tabs(bool(self._indent_spaces))
            self.view.set_indent_width(self._indent_width or -1)
        if hasattr(self, "indent_btn"):
            self._update_status()
        if self._zoom_css is not None:
            self._apply_zoom()                  # the zoom is relative to the font setting

    # ================================================================== status
    def toast(self, text, timeout=2):
        self.toasts.add_toast(Adw.Toast(title=GLib.markup_escape_text(text), timeout=timeout))

    def _update_title(self):
        modified = self.buffer.get_modified()
        self.title_widget.set_title(("• " if modified else "") + self.info.name)
        self.set_title(("• " if modified else "") + f"{self.info.name} – anySCP")
        self.save_btn.set_sensitive(modified)

    def _on_mark_set(self, _buf, _it, mark):
        if mark is self.buffer.get_selection_bound():
            self._update_status()

    def _update_status(self):
        buf = self.buffer
        it = buf.get_iter_at_mark(buf.get_insert())
        text = f"Ln {it.get_line() + 1}, Col {it.get_line_offset() + 1}"
        sel = buf.get_selection_bounds()
        if sel:
            n = sel[1].get_offset() - sel[0].get_offset()
            text += f" ({n:,} selected)"
        self.pos_label.set_text(text)
        width = self._effective_indent()
        self.indent_btn.set_label(f"Spaces: {width}" if self._indent_spaces else f"Tab Size: {width}")
        self.eol_btn.set_label(EOL_NAMES[self.newline])
        self.enc_label.set_text(self.encoding.upper() + (" with BOM" if self.has_bom else ""))
        self.lang_btn.set_label(self.language.get_name() if self.language is not None else "Plain Text")

    # ================================================================== search
    def _focus_in(self, widget) -> bool:
        focus = self.get_focus()
        return focus is not None and (focus is widget or focus.is_ancestor(widget))

    def _start_search(self, replace=False):
        """Ctrl+F, Ctrl+H, as in VS Code: the find box gets the selection
        (Ctrl+F: else the word at the cursor); Ctrl+H opens the replace row
        and goes to it when there is something to find.  In a tree, Ctrl+F
        goes to the tree's filter; a table or preview makes room for the
        text."""
        tree_filter = getattr(self.structure, "search", None)
        if not replace and tree_filter is not None and (
                self.mode == VIEW or self._focus_in(self.structure)):
            tree_filter.grab_focus()
            tree_filter.select_region(0, -1)
            return
        if self.kind is not None and self.mode == VIEW:
            self.set_mode(SPLIT, remember=False)
        was_open = self.find_revealer.get_reveal_child()
        in_find = self._focus_in(self.search_entry)
        seeded = False
        if not in_find:
            seed = self._search_seed(word=not replace)
            if seed:
                seeded = True
                if seed != self.search_entry.get_text():
                    self.search_entry.set_text(seed)              # which finds it
                else:
                    self._find(True, from_start=True)
        self.replace_toggle.set_active(replace or (was_open and self.replace_toggle.get_active()))
        self.find_revealer.set_reveal_child(True)
        target = self.replace_entry if replace and (seeded or in_find) and self.search_entry.get_text() \
            else self.search_entry
        target.grab_focus()
        target.select_region(0, -1)

    def _search_seed(self, word=True) -> str:
        """The selection when it is on one line; else the word at the cursor
        (selected, so that the search starts at it)."""
        buf = self.buffer
        sel = buf.get_selection_bounds()
        if sel:
            return buf.get_text(sel[0], sel[1], False) if sel[0].get_line() == sel[1].get_line() else ""
        it = buf.get_iter_at_mark(buf.get_insert())
        if not word or not (it.inside_word() or it.ends_word()):
            return ""
        start, end = it.copy(), it.copy()
        if not start.starts_word():
            start.backward_word_start()
        if not end.ends_word():
            end.forward_word_end()
        buf.select_range(start, end)
        return buf.get_text(start, end, False)

    def _close_find(self):
        self.find_revealer.set_reveal_child(False)
        if self.text_side.get_visible():
            self.view.grab_focus()

    def _on_find_revealed(self, *_a):
        shown = self.find_revealer.get_reveal_child()
        if self.search_context is not None:
            self.search_context.set_highlight(shown)          # as in VS Code: no marks once it is closed
            self._mark_match(shown)
        if shown:
            if not self._focus_in(self.find_revealer):
                self.search_entry.grab_focus()
            self._update_count()
        elif self._focus_in(self.find_revealer) and self.text_side.get_visible():
            self.view.grab_focus()

    def _on_replace_toggled(self, btn):
        shown = btn.get_active()
        btn.set_icon_name("pan-down-symbolic" if shown else "pan-end-symbolic")
        moving = not shown and self._focus_in(self.replace_entry)
        for widget in self._replace_row:
            widget.set_visible(shown)
        if moving:
            self.search_entry.grab_focus()

    def _on_escape(self, *_a):
        if self.find_revealer.get_reveal_child():
            self._close_find()
            return True
        return False

    def _on_search_options(self):
        if self.search_context is None:
            return
        self.search_settings.set_case_sensitive(self.case_btn.get_active())
        self.search_settings.set_at_word_boundaries(self.word_btn.get_active())
        self.search_settings.set_regex_enabled(self.regex_btn.get_active())
        if self.search_entry.get_text():
            self._find(True, from_start=True)        # this match if it still is one, else the next
        self._update_count()

    def _on_search_changed(self, entry):
        if self.search_context is not None:
            text = entry.get_text()
            self.search_settings.set_search_text(text or None)
            if text:                            # (set_text empties the field first)
                self._find(True, from_start=True)
            else:
                self._mark_match(False)
            self._update_count()

    def _update_count(self):
        self.find_field.remove_css_class("error")
        self.count_label.remove_css_class("error")
        if self.search_context is None or not self.search_entry.get_text():
            self.count_label.set_text("")
            return
        error = self.search_context.get_regex_error()
        if error is not None:
            self.count_label.set_text("Bad pattern")
            self.count_label.set_tooltip_text(error.message)
            self.find_field.add_css_class("error")
            self._mark_match(False)
            return
        self.count_label.set_tooltip_text(None)
        total = self.search_context.get_occurrences_count()
        if total < 0:
            return
        if total == 0:
            self.count_label.set_text("No results")
            self.count_label.add_css_class("error")
            self._mark_match(False)
            return
        here = self._current_match()
        pos = self.search_context.get_occurrence_position(here[0], here[1]) if here else 0
        self.count_label.set_text(f"{pos} of {total}" if pos > 0 else f"{total} found")
        if pos == 0:
            self._mark_match(False)             # no longer a match (options, edits)

    def _on_search_key(self, _c, keyval, _code, state):
        if keyval in (Gdk.KEY_Return, Gdk.KEY_KP_Enter) and state & Gdk.ModifierType.SHIFT_MASK:
            self._find(False)
            return True
        if keyval == Gdk.KEY_Escape:
            return self._on_escape()
        return False

    def _find(self, forward=True, from_start=False):
        if self.search_context is None or not self.search_entry.get_text():
            if not self.find_revealer.get_reveal_child():
                self._start_search()
            return
        here = self._current_match()
        if here is None:
            cursor = self.buffer.get_iter_at_mark(self.buffer.get_insert())
            here = (cursor, cursor)
        start = here[0] if from_start or not forward else here[1]
        if forward:
            found, s, e, _wrapped = self.search_context.forward(start)
        else:
            found, s, e, _wrapped = self.search_context.backward(start)
        if found:
            self._select_match(s, e)
        self._update_count()

    def _current_match(self):
        """This match: the selection, or else the match last found while the
        cursor is still on it.  Selecting the text in the find field takes
        the primary selection, and the text then drops its own (X11,
        Wayland, and GTK's own on Windows)."""
        buf = self.buffer
        sel = buf.get_selection_bounds()
        if sel:
            return sel
        if self._match_marks is not None:
            s, e = (buf.get_iter_at_mark(m) for m in self._match_marks)
            cursor = buf.get_iter_at_mark(buf.get_insert())
            if not s.equal(e) and (cursor.equal(s) or cursor.equal(e)):
                return s, e
        return None

    def _select_match(self, s, e):
        buf = self.buffer
        if self._match_marks is None:
            self._match_marks = (buf.create_mark(None, s, True), buf.create_mark(None, e, False))
        else:
            buf.move_mark(self._match_marks[0], s)
            buf.move_mark(self._match_marks[1], e)
        buf.select_range(s, e)
        self._mark_match(self.find_revealer.get_reveal_child())
        self.view.scroll_to_iter(buf.get_iter_at_mark(self._match_marks[0]), 0.2, False, 0, 0)

    def _mark_match(self, show: bool):
        """Frame the current match, apart from the other ones, or not."""
        if GtkSource is None:
            return
        marks = self._match_marks if show else None
        if marks is not None and self.buffer.get_iter_at_mark(marks[0]).equal(self.buffer.get_iter_at_mark(marks[1])):
            marks = None
        if marks is not None or self.view.current_match is not None:
            self.view.current_match = marks        # (the marks move: draw again in any case)
            self.view.queue_draw()

    def _replace(self, all_=False):
        if self.search_context is None or not self.search_entry.get_text():
            return
        repl = self.replace_entry.get_text()
        if all_:
            try:
                n = self.search_context.replace_all(repl, -1)
            except GLib.Error as err:
                self.toast(err.message)
                return
            self.toast(f"Replaced {n} occurrence{'s' if n != 1 else ''}")
            return
        here = self._current_match()
        if here is not None and self.search_context.get_occurrence_position(here[0], here[1]) > 0:
            buf = self.buffer
            after = buf.create_mark(None, here[1], False)
            try:
                self.search_context.replace(here[0], here[1], repl, -1)
                buf.place_cursor(buf.get_iter_at_mark(after))      # the next match is after it
            except GLib.Error as err:
                self.toast(err.message)
                return
            finally:
                buf.delete_mark(after)
        self._find(True)

    # ================================================================== io
    def _text_bytes(self) -> bytes:
        start, end = self.buffer.get_bounds()
        text = self.buffer.get_text(start, end, True)
        if self.newline != "\n":
            text = text.replace("\n", self.newline)
        if self.has_bom:
            text = "﻿" + text
        try:
            return text.encode(self.encoding)
        except UnicodeEncodeError:
            self.toast(f"Saved as UTF-8: {self.encoding.upper()} cannot hold some of the characters", timeout=5)
            self.encoding = "utf-8"
            self._update_status()
            return text.encode("utf-8")

    def save(self, then=None):
        if not self.buffer.get_modified() and then is None:
            return
        data = self._text_bytes()
        path = self.info.path
        saved_version = self._version
        self.save_btn.set_sensitive(False)

        def job(fs):
            writer = fs.open_write(path, 0, len(data))
            try:
                for i in range(0, len(data), 256 * 1024):
                    writer.write(data[i:i + 256 * 1024])
            finally:
                writer.close()
            return True

        def done(_r):
            # Edits typed while the upload was running stay unsaved.
            if self._version == saved_version:
                self.buffer.set_modified(False)
            else:
                self._update_title()
            if not self._closing:
                self.toast("Saved" if self.pane.is_local else "Saved to the server")
            if self.pane.path == posixpath.dirname(path):
                self.pane.refresh(quiet=True)
            if then:
                then()

        def failed(exc):
            self._update_title()
            show_error(self, "Save Failed", exc)
        self.backend.run(job, done, failed)

    def reload(self):
        def do_reload():
            def load(fs):
                reader = fs.open_read(self.info.path)
                try:
                    chunks = []
                    while chunk := reader.read(256 * 1024):
                        chunks.append(chunk)
                    return b"".join(chunks)
                finally:
                    reader.close()

            def loaded(data):
                text, self.encoding = _decode(data)
                self.has_bom = text.startswith("﻿")
                text = text.lstrip("﻿")
                self.newline = _newline(text)
                text = text.replace("\r\n", "\n").replace("\r", "\n")
                line = self.buffer.get_iter_at_mark(self.buffer.get_insert()).get_line()
                self.buffer.begin_irreversible_action()
                self.buffer.set_text(text)
                self.buffer.end_irreversible_action()
                self.buffer.set_modified(False)
                self.goto(min(line, self.buffer.get_line_count() - 1))
                if self.kind == tf.MARKDOWN and self.structure is not None:
                    self.structure.reload_images()
                self._update_status()
                self.toast("Reloaded")
            self.backend.run(load, loaded, lambda exc: show_error(self, "Reload Failed", exc))
        if self.buffer.get_modified():
            alert(self, "Discard Changes?", "Reloading replaces your unsaved changes.",
                  responses=(("cancel", "_Cancel"), ("reload", "_Reload")), close="cancel",
                  destructive="reload", callback=lambda rid: do_reload() if rid == "reload" else None)
        else:
            do_reload()

    def _on_close_request(self, *_a):
        if not self.buffer.get_modified():
            self._cleanup()
            return False

        def response(rid):
            if rid == "save":
                self.save(then=self.force_close)
            elif rid == "discard":
                self.force_close()
        alert(self, "Save Changes?", f"“{self.info.name}” has unsaved changes.",
              responses=(("cancel", "_Cancel"), ("discard", "_Discard"), ("save", "_Save")),
              default="save", close="cancel", suggested="save", destructive="discard", callback=response)
        return True

    def _cleanup(self):
        if self._closing:
            return
        self._closing = True
        if self._structure_timer:
            GLib.source_remove(self._structure_timer)
            self._structure_timer = 0
        self.settings.disconnect(self._settings_cb)
        if self._dark_handler:
            Adw.StyleManager.get_default().disconnect(self._dark_handler)
            self._dark_handler = 0
        if self._zoom_css is not None:
            Gtk.StyleContext.remove_provider_for_display(Gdk.Display.get_default(), self._zoom_css)
            self._zoom_css = None

    def force_close(self):
        self.buffer.set_modified(False)
        self.close()


def _handled(callback):
    """A shortcut action: the callback's own answer, or True (handled)."""
    def run(*_a):
        result = callback()
        return True if result is None else bool(result)
    return run


_yaml_checked: list[bool] = []


def _has_yaml() -> bool:
    if not _yaml_checked:
        try:
            import yaml  # noqa: F401
            _yaml_checked.append(True)
        except ImportError:
            _yaml_checked.append(False)
    return _yaml_checked[0]
