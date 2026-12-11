# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 anySCP contributors
"""The structured side of the editor: a tree of a JSON, XML, YAML, TOML or
INI file (each node takes you to its line), and a table of a CSV or TSV
file whose cells can be edited."""

from __future__ import annotations

from gi.repository import Gio, GLib, GObject, Gtk, Pango

from .. import textformats as tf

BADGES = {"object": "{ }", "array": "[ ]", "string": "abc", "number": "123", "bool": "T/F", "null": "∅",
          "element": "< >", "section": "[ ]", "key": "=", "item": "–", "heading": "#"}
MAX_CHILDREN = 5000             # rows shown under one node; the rest are summed up


# --------------------------------------------------------------------------
# Tree
# --------------------------------------------------------------------------

class NodeItem(GObject.Object):
    __gtype_name__ = "AnyscpOutlineNode"

    def __init__(self, node: tf.Node | None, path: tuple, more: int = 0):
        super().__init__()
        self.node = node
        self.path = path            # labels from the top: to keep expanded rows expanded
        self.more = more            # a "… N more" row


def _store(nodes, parent_path=()) -> Gio.ListStore:
    store = Gio.ListStore.new(NodeItem)
    items = []
    for i, node in enumerate(nodes[:MAX_CHILDREN]):
        items.append(NodeItem(node, parent_path + ((node.label, i),)))
    if len(nodes) > MAX_CHILDREN:
        items.append(NodeItem(None, parent_path + (("…", -1),), more=len(nodes) - MAX_CHILDREN))
    store.splice(0, 0, items)
    return store


def _filter(nodes, needle):
    """The nodes that match, with their ancestors; a match keeps all of its
    own children, to look into."""
    out = []
    for node in nodes:
        hit = needle in node.label.lower() or needle in node.value.lower()
        children = _filter(node.children, needle)
        if hit or children:
            out.append(tf.Node(node.label, node.value, node.kind, node.line, node.col,
                               children or (node.children if hit else []), node.count))
    return out


class OutlineView(Gtk.Box):
    """``activate(node)`` is called when a node is chosen."""

    __gtype_name__ = "AnyscpOutlineView"

    def __init__(self, kind: str, activate):
        super().__init__(orientation=Gtk.Orientation.VERTICAL)
        self.add_css_class("outline-view")
        self.kind = kind
        self.activate_cb = activate
        self.nodes: list[tf.Node] = []
        self._needle = ""
        self._quiet = False

        bar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
        bar.add_css_class("structure-bar")
        self.search = Gtk.SearchEntry(placeholder_text="Filter keys and values", hexpand=True)
        self.search.connect("search-changed", self._on_search)
        bar.append(self.search)
        expand = Gtk.Button(icon_name="view-list-symbolic", tooltip_text="Expand all")
        expand.add_css_class("flat")
        expand.connect("clicked", lambda *_a: self.expand_all())
        collapse = Gtk.Button(icon_name="view-restore-symbolic", tooltip_text="Collapse all")
        collapse.add_css_class("flat")
        collapse.connect("clicked", lambda *_a: self.collapse_all())
        bar.append(expand)
        bar.append(collapse)
        self.append(bar)

        self.banner = Gtk.Label(xalign=0, wrap=True, wrap_mode=Pango.WrapMode.WORD_CHAR, visible=False)
        self.banner.add_css_class("structure-banner")
        self.append(self.banner)

        factory = Gtk.SignalListItemFactory()
        factory.connect("setup", self._setup)
        factory.connect("bind", self._bind)
        self.tree = None
        self.selection = Gtk.SingleSelection(autoselect=False, can_unselect=True)
        self.selection.connect("selection-changed", self._on_selected)
        self.list = Gtk.ListView(model=self.selection, factory=factory, single_click_activate=False)
        self.list.add_css_class("outline-list")
        self.list.connect("activate", self._on_activate)
        self.empty = Gtk.Label(label="Nothing to show", vexpand=True, css_classes=["dim-label"])
        scroller = Gtk.ScrolledWindow(child=self.list, vexpand=True, hscrollbar_policy=Gtk.PolicyType.NEVER)
        self.stack = Gtk.Stack()
        self.stack.add_named(scroller, "list")
        self.stack.add_named(self.empty, "empty")
        self.append(self.stack)

    # ------------------------------------------------------------------ rows
    def _setup(self, _factory, item):
        expander = Gtk.TreeExpander()
        box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        badge = Gtk.Label(width_chars=3, xalign=0.5)
        badge.add_css_class("outline-badge")
        key = Gtk.Label(xalign=0, ellipsize=Pango.EllipsizeMode.END)
        key.add_css_class("outline-key")
        value = Gtk.Label(xalign=0, hexpand=True, ellipsize=Pango.EllipsizeMode.END)
        value.add_css_class("outline-value")
        count = Gtk.Label(xalign=1)
        count.add_css_class("dim-label")
        count.add_css_class("numeric")
        count.add_css_class("caption")
        for w in (badge, key, value, count):
            box.append(w)
        expander.set_child(box)
        expander._parts = (badge, key, value, count)
        item.set_child(expander)

    def _bind(self, _factory, item):
        row = item.get_item()
        expander = item.get_child()
        expander.set_list_row(row)
        badge, key, value, count = expander._parts
        entry = row.get_item()
        node = entry.node
        if node is None:
            badge.set_text("")
            key.set_text(f"… and {entry.more:,} more")
            value.set_text("")
            count.set_text("")
            return
        badge.set_text(BADGES.get(node.kind, ""))
        for kind in BADGES:
            badge.remove_css_class(f"kind-{kind}")
            value.remove_css_class(f"kind-{kind}")
        badge.add_css_class(f"kind-{node.kind}")
        value.add_css_class(f"kind-{node.kind}")
        key.set_text(node.label or "(root)")
        shown = node.value
        if node.kind == "string":
            shown = f"“{shown}”"
        value.set_text(shown)
        value.set_tooltip_text(node.value if len(node.value) > 40 else None)
        if node.count is not None and node.kind in ("object", "array", "element", "section", "key", "item"):
            noun = {"array": "item", "object": "key"}.get(node.kind, "")
            count.set_text(f"{node.count:,} {noun}{'s' if node.count != 1 and noun else ''}".strip())
        else:
            count.set_text("")

    # ------------------------------------------------------------------ data
    def set_outline(self, outline: tf.Outline):
        self.nodes = outline.nodes
        if outline.error is not None:
            self.banner.set_text(f"⚠ {outline.error}")
            self.banner.set_visible(True)
        else:
            self.banner.set_visible(False)
        self._rebuild()

    def _rebuild(self):
        expanded = self._expanded_paths()
        first = self.tree is None
        nodes = _filter(self.nodes, self._needle) if self._needle else self.nodes
        root = _store(nodes)
        self.tree = Gtk.TreeListModel.new(root, False, False, self._children)
        self._quiet = True
        self.selection.set_model(self.tree)
        self.selection.set_selected(Gtk.INVALID_LIST_POSITION)
        self._quiet = False
        if self._needle:
            self.expand_all(limit=3000)
        elif first:
            total = _total(nodes, 400)
            if total < 60:
                self.expand_all()
            elif len(nodes) == 1:
                self._expand_level(1)
        else:
            self._restore(expanded)
        self.stack.set_visible_child_name("list" if nodes else "empty")

    def _children(self, entry):
        node = entry.node
        if node is None or not node.children:
            return None
        return _store(node.children, entry.path)

    def _expanded_paths(self) -> set:
        out = set()
        if self.tree is None:
            return out
        for i in range(self.tree.get_n_items()):
            row = self.tree.get_item(i)
            if row is not None and row.get_expanded():
                out.add(row.get_item().path)
        return out

    def _restore(self, paths: set):
        if not paths:
            return
        i = 0
        while i < self.tree.get_n_items():
            row = self.tree.get_item(i)
            if row.get_item().path in paths and row.is_expandable():
                row.set_expanded(True)
            i += 1

    def expand_all(self, limit=20000):
        i = 0
        while i < self.tree.get_n_items() and i < limit:
            row = self.tree.get_item(i)
            if row.is_expandable():
                row.set_expanded(True)
            i += 1

    def _expand_level(self, depth):
        for i in range(self.tree.get_n_items()):
            row = self.tree.get_item(i)
            if row.get_depth() < depth and row.is_expandable():
                row.set_expanded(True)

    def collapse_all(self):
        for i in range(self.tree.get_n_items() - 1, -1, -1):
            row = self.tree.get_item(i)
            if row is not None and row.get_depth() == 0:
                row.set_expanded(False)

    def _on_search(self, entry):
        self._needle = entry.get_text().strip().lower()
        self._rebuild()

    def _on_selected(self, *_a):
        if self._quiet:
            return
        row = self.selection.get_selected_item()
        if row is not None and row.get_item().node is not None:
            self.activate_cb(row.get_item().node, False)

    def _on_activate(self, _view, position):
        row = self.tree.get_item(position)
        if row is not None and row.get_item().node is not None:
            self.activate_cb(row.get_item().node, True)


def _total(nodes, limit):
    n = 0
    stack = list(nodes)
    while stack and n < limit:
        node = stack.pop()
        n += 1
        stack.extend(node.children)
    return n


# --------------------------------------------------------------------------
# Table
# --------------------------------------------------------------------------

class RowItem(GObject.Object):
    __gtype_name__ = "AnyscpTableRow"

    def __init__(self, index: int):
        super().__init__()
        self.index = index          # in TableModel.rows


class TableModel(GObject.Object, Gio.ListModel):
    """The rows of the table, made as they are shown: a large file does not
    cost a GObject per row."""

    __gtype_name__ = "AnyscpTableModel"

    def __init__(self):
        super().__init__()
        self.rows: list[list[str]] = []
        self.first = 0              # 1 when the first row is the header

    def do_get_item_type(self):
        return RowItem.__gtype__

    def do_get_n_items(self):
        return max(0, len(self.rows) - self.first)

    def do_get_item(self, position):
        if 0 <= position < len(self.rows) - self.first:
            return RowItem(position + self.first)
        return None

    def replace(self, rows, first):
        old = self.do_get_n_items()
        self.rows = rows
        self.first = first
        self.items_changed(0, old, self.do_get_n_items())


class TableView(Gtk.Box):
    """``edit(row, column, text)`` is called when a cell has been changed."""

    __gtype_name__ = "AnyscpTableView"

    def __init__(self, edit, header=True):
        super().__init__(orientation=Gtk.Orientation.VERTICAL)
        self.add_css_class("table-view")
        self.edit_cb = edit
        self.table: tf.Table | None = None
        self.header = header
        self._columns: list[Gtk.ColumnViewColumn] = []
        self._numeric: list[bool] = []

        bar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        bar.add_css_class("structure-bar")
        self.header_check = Gtk.CheckButton(label="First row is the header", active=header)
        self.header_check.connect("toggled", lambda b: self._set_header(b.get_active()))
        bar.append(self.header_check)
        self.summary = Gtk.Label(xalign=1, hexpand=True, ellipsize=Pango.EllipsizeMode.END)
        self.summary.add_css_class("dim-label")
        self.summary.add_css_class("caption")
        bar.append(self.summary)
        self.append(bar)
        self.banner = Gtk.Label(xalign=0, wrap=True, visible=False)
        self.banner.add_css_class("structure-banner")
        self.append(self.banner)

        self.model = TableModel()
        self.selection = Gtk.SingleSelection(model=self.model, autoselect=False, can_unselect=True)
        self.view = Gtk.ColumnView(model=self.selection, show_row_separators=True, show_column_separators=True,
                                   reorderable=False)
        self.view.add_css_class("data-table")
        self.view.connect("activate", self._on_activate)
        # The cells take the clicks (a double-click activates the row): which
        # cell it was is where the button was pressed, seen first from here.
        self._pressed_at: tuple[float, float] | None = None
        press = Gtk.GestureClick(button=0, propagation_phase=Gtk.PropagationPhase.CAPTURE)
        press.connect("pressed", lambda _g, _n, x, y: setattr(self, "_pressed_at", (x, y)))
        self.view.add_controller(press)
        scroller = Gtk.ScrolledWindow(child=self.view, vexpand=True, hexpand=True)
        self.append(scroller)

    def set_table(self, table: tf.Table):
        self.table = table
        width = max((len(r) for r in table.rows), default=0)
        if width != len(self._columns) - 1 or not self._columns:
            self._build_columns(width)
        first = 1 if self.header and table.rows else 0
        self._numeric = [_numeric_column(table.rows[first:first + 200], c) for c in range(width)]
        for c in range(width):
            col = self._columns[c + 1]
            title = table.rows[0][c] if first and c < len(table.rows[0]) else _column_name(c)
            col.set_title(title.replace("\n", " ") or _column_name(c))
        self.model.replace(table.rows, first)
        n = len(table.rows) - first
        text = f"{n:,} row{'s' if n != 1 else ''} · {width} column{'s' if width != 1 else ''}"
        if table.truncated:
            text += f" (first {tf.MAX_TABLE_ROWS:,} rows)"
        self.summary.set_text(text + " · double-click a cell to edit it")
        if table.error is not None:
            self.banner.set_text(f"⚠ {table.error}")
        self.banner.set_visible(table.error is not None)

    def _set_header(self, header):
        self.header = header
        if self.table is not None:
            self._columns.clear()
            for col in list(self.view.get_columns()):
                self.view.remove_column(col)
            self.set_table(self.table)

    def _build_columns(self, width):
        for col in list(self.view.get_columns()):
            self.view.remove_column(col)
        self._columns = []
        number = Gtk.SignalListItemFactory()
        number.connect("setup", lambda _f, item: item.set_child(Gtk.Label(xalign=1, css_classes=["dim-label",
                                                                                              "numeric"])))
        number.connect("bind", lambda _f, item: item.get_child().set_text(
            str(item.get_item().index + (0 if self.model.first else 1))))
        col = Gtk.ColumnViewColumn(title="", factory=number, fixed_width=56)
        self.view.append_column(col)
        self._columns.append(col)
        sample = self.table.rows[:100] if self.table else []
        for c in range(width):
            factory = Gtk.SignalListItemFactory()
            factory.connect("setup", self._setup_cell, c)
            factory.connect("bind", self._bind_cell, c)
            chars = max((len(r[c]) for r in sample if c < len(r)), default=4)
            col = Gtk.ColumnViewColumn(title=_column_name(c), factory=factory, resizable=True,
                                       fixed_width=max(70, min(360, 16 + chars * 8)))
            self.view.append_column(col)
            self._columns.append(col)

    def _setup_cell(self, _factory, item, column):
        label = Gtk.Label(xalign=0, ellipsize=Pango.EllipsizeMode.END)
        label.add_css_class("table-cell")
        label._anyscp_cell = (item, column)
        item.set_child(label)

    def _bind_cell(self, _factory, item, column):
        label = item.get_child()
        row = self.model.rows[item.get_item().index]
        text = row[column] if column < len(row) else ""
        label.set_text(text.replace("\n", " ⏎ "))
        numeric = column < len(self._numeric) and self._numeric[column]
        label.set_xalign(1 if numeric else 0)
        label.set_tooltip_text(text if len(text) > 30 or "\n" in text else None)

    def _on_activate(self, _view, position):
        """A double-click on a cell, or Enter on a row (its first cell):
        edit it, once the click is over (the row takes the focus)."""
        row = self.model.get_item(position)
        if row is None:
            return
        cell = None
        if self._pressed_at is not None:
            picked = self.view.pick(*self._pressed_at, Gtk.PickFlags.DEFAULT)
            self._pressed_at = None
            while picked is not None and getattr(picked, "_anyscp_cell", None) is None:
                picked = picked.get_parent()
            if picked is not None:
                item, column = picked._anyscp_cell
                if item.get_item() is not None and item.get_item().index == row.index:
                    cell = (column, picked)
        if cell is None:
            cell = (0, self._cell_widget(row.index, 0))
        column, anchor = cell
        GLib.idle_add(lambda: self.start_edit(row.index, column, anchor or self.view) and False)

    def _cell_widget(self, index, column):
        stack = [self.view]
        while stack:
            widget = stack.pop()
            cell = getattr(widget, "_anyscp_cell", None)
            if cell is not None and cell[1] == column and cell[0].get_item() is not None \
                    and cell[0].get_item().index == index:
                return widget
            child = widget.get_first_child()
            while child is not None:
                stack.append(child)
                child = child.get_next_sibling()
        return None

    def start_edit(self, row_index, column, anchor):
        row = self.model.rows[row_index]
        text = row[column] if column < len(row) else ""
        popover = Gtk.Popover(position=Gtk.PositionType.BOTTOM)
        popover.set_parent(anchor)
        box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        entry = Gtk.Entry(text=text, width_chars=max(24, min(60, len(text) + 4)))
        ok = Gtk.Button(label="Set")
        ok.add_css_class("suggested-action")
        box.append(entry)
        box.append(ok)
        popover.set_child(box)

        def commit(*_a):
            value = entry.get_text()
            popover.popdown()
            if value != text:
                self.edit_cb(row_index, column, value, text)
        entry.connect("activate", commit)
        ok.connect("clicked", commit)
        popover.connect("closed", lambda p: GLib.idle_add(lambda: (p.unparent(), False)[1]))
        popover.popup()
        entry.grab_focus()


def _column_name(c: int) -> str:
    name = ""
    c += 1
    while c:
        c, r = divmod(c - 1, 26)
        name = chr(65 + r) + name
    return name


def _numeric_column(rows, c) -> bool:
    seen = 0
    for row in rows:
        if c >= len(row) or not row[c].strip():
            continue
        try:
            float(row[c].replace(",", "").strip())
        except ValueError:
            return False
        seen += 1
    return seen > 0
