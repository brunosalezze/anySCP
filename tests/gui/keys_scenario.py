# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 anySCP contributors
"""The editor's keyboard, with real key presses (XTest) in the real app.

Linux, under Xvfb (there is neither a window manager nor another app to get
the keys):
    xvfb-run -a dbus-run-session -- python3 tests/gui/keys_scenario.py

A local and a server file (a throwaway SFTP server, sftp_server.py), a CSV
table and a Markdown file are opened in the editor, and edited, searched and
saved with the keys a user expects: Ctrl+S; Ctrl+A, C, X, V, Ctrl/Shift+Insert
(checked against another program's clipboard: this script, run with
--clipboard); Ctrl+Z, Ctrl+Y, Ctrl+Shift+Z, also after an edit made in the
table or the preview; the find box (Ctrl+F, Ctrl+H, Enter, Shift+Enter,
Ctrl+Alt+Enter, Alt+C/W/R, Escape, F3); go to line; line commands; zoom;
closing with unsaved changes (Ctrl+W, Ctrl+Q); and the function key bar over the
tabs (F7, a click on Rename).

Prints each check; the exit code is 0 when all passed.
"""

import ast
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import traceback

os.environ["GDK_BACKEND"] = "x11"

if sys.argv[1:2] == ["--clipboard"]:
    # Another program: "read" prints repr(the clipboard's text); "own TEXT"
    # copies TEXT and keeps the clipboard for a minute.
    import gi
    gi.require_version("Gtk", "4.0")
    gi.require_version("Gdk", "4.0")
    from gi.repository import Gdk, GLib, Gtk
    Gtk.init()
    clipboard = Gdk.Display.get_default().get_clipboard()
    loop = GLib.MainLoop()
    if sys.argv[2] == "read":
        def done(c, result):
            try:
                print(repr(c.read_text_finish(result)), flush=True)
            except GLib.Error as err:
                print(repr(f"ERROR {err.message}"), flush=True)
            loop.quit()
        clipboard.read_text_async(None, done)
        GLib.timeout_add_seconds(8, loop.quit)
    else:
        clipboard.set(sys.argv[3])
        GLib.timeout_add_seconds(60, loop.quit)
    loop.run()
    sys.exit(0)

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(os.path.dirname(HERE))
BASE = tempfile.mkdtemp(prefix="anyscp-keys-")
D = {k: os.path.join(BASE, k) for k in ("remote", "local", "config", "cache")}
for p in D.values():
    os.makedirs(p)
FILES = {
    ("local", "notes.txt"): "alpha beta\ngamma delta\nalpha omega\n",
    ("remote", "script.py"): "def f():\n    return 1\n",
    ("local", "data.csv"): "name,qty\napple,7\npear,2\n",
    ("local", "readme.md"): "# Title\n\n- [ ] task one\n- [ ] task two\n",
}
for (where, name), content in FILES.items():
    with open(os.path.join(D[where], name), "w", encoding="utf-8", newline="\n") as fh:
        fh.write(content)

INFO_PATH = os.path.join(BASE, "server.json")
SERVER = subprocess.Popen([sys.executable, "-s", os.path.join(HERE, "sftp_server.py"), D["remote"], "tester",
                           "secret", INFO_PATH], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
for _ in range(200):
    if os.path.exists(INFO_PATH) and os.path.getsize(INFO_PATH):
        break
    time.sleep(0.1)
with open(INFO_PATH, encoding="utf-8") as fh:
    INFO = json.load(fh)
os.environ.update(ANYSCP_CONFIG_DIR=D["config"], ANYSCP_CACHE_DIR=D["cache"], ANYSCP_NO_KEYRING="1")
with open(os.path.join(D["config"], "known_hosts"), "w", encoding="utf-8") as fh:
    fh.write(INFO["known_hosts"] + "\n")
sys.path.insert(0, REPO)
sys.path.insert(0, HERE)

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
gi.require_version("GdkX11", "4.0")
from gi.repository import GdkX11, Gio, GLib, Gtk
from xpointer import XPointer

from anyscp import textformats as tf
from anyscp.app import AnySCPApplication
from anyscp.config import new_site

RESULTS = []
X = XPointer()


def check(name, ok, detail=""):
    RESULTS.append((name, bool(ok)))
    print(("PASS " if ok else "FAIL ") + name + (f"  -- {detail!r}" if not ok and detail != "" else ""), flush=True)


def spin(cond, timeout=10.0):
    ctx = GLib.MainContext.default()
    end = time.monotonic() + timeout
    tick = GLib.timeout_add(20, lambda: True)
    try:
        while time.monotonic() < end:
            if cond():
                return True
            ctx.iteration(True)
        return cond()
    finally:
        GLib.source_remove(tick)


def pump(seconds=0.15):
    spin(lambda: False, seconds)


def press(*combos):
    for combo in combos:
        X.key(combo)
        pump()


def typed(text):
    X.type(text)
    pump(0.25)


def read(where, name):
    with open(os.path.join(D[where], name), encoding="utf-8", newline="") as fh:
        return fh.read()


def clip_read():
    """The clipboard's text, as another program pastes it."""
    proc = subprocess.Popen([sys.executable, os.path.abspath(__file__), "--clipboard", "read"],
                            stdout=subprocess.PIPE, text=True)
    spin(lambda: proc.poll() is not None, 12)          # this app answers while it waits
    out = proc.stdout.read().strip()
    try:
        return ast.literal_eval(out)
    except (ValueError, SyntaxError):
        return out


def clip_own(text):
    """Another program copies text (and keeps the clipboard until stopped)."""
    proc = subprocess.Popen([sys.executable, os.path.abspath(__file__), "--clipboard", "own", text])
    pump(1.0)
    return proc


def xid(win):
    return GdkX11.X11Surface.get_xid(win.get_surface())


def focus(win):
    X.place(xid(win), 0, 0)
    X.focus(xid(win))
    pump(0.4)


def click(widget, double=False):
    root = widget.get_root()
    _ok, rect = widget.compute_bounds(root)
    ox, oy = X.origin(xid(root))
    sx, sy = root.get_surface_transform()
    x = ox + sx + rect.get_x() + rect.get_width() / 2
    y = oy + sy + rect.get_y() + rect.get_height() / 2
    X.move(x, y)
    pump(0.2)
    for _ in range(2 if double else 1):
        X.button(True)
        X.button(False)
        pump(0.05)
    pump(0.3)


def descendants(widget):
    child = widget.get_first_child()
    while child is not None:
        yield child
        yield from descendants(child)
        child = child.get_next_sibling()


def text_of(win):
    start, end = win.buffer.get_bounds()
    return win.buffer.get_text(start, end, True)


def selected(win):
    sel = win.buffer.get_selection_bounds()
    return win.buffer.get_text(sel[0], sel[1], True) if sel else ""


def cursor_line(win):
    return win.buffer.get_iter_at_mark(win.buffer.get_insert()).get_line()


def focus_in(win, widget):
    f = win.get_focus()
    return f is not None and (f is widget or f.is_ancestor(widget))


def info_of(pane, name):
    return next(e for e in pane.entries if e.name == name)


def open_editor(app, page, pane, name):
    from anyscp.ui.editor import EditorWindow

    def found():
        return next((w for w in app.get_windows()
                     if isinstance(w, EditorWindow) and w.info.name == name and w.get_mapped()), None)
    page.edit_file(pane, info_of(pane, name))             # what a double-click does
    spin(lambda: found() is not None, 15)
    win = found()
    if win is not None:
        focus(win)
    return win


def closed(app, win):
    return spin(lambda: win not in app.get_windows(), 5)


# ---------------------------------------------------------------------------- the checks
def plain_text(app, page):
    win = open_editor(app, page, page.local_pane, "notes.txt")
    check("notes.txt opens in the editor", win is not None)
    if win is None:
        return
    orig = FILES["local", "notes.txt"]
    check("the text has the keyboard focus", win.get_focus() is win.view, win.get_focus())

    press("ctrl+z")
    check("Ctrl+Z right after opening changes nothing", text_of(win) == orig and not win.buffer.get_modified())
    press("ctrl+End")
    typed("zeta")
    check("typing goes into the text", text_of(win) == orig + "zeta", text_of(win))
    press("ctrl+z")
    check("Ctrl+Z undoes it", text_of(win) == orig, text_of(win))
    press("ctrl+y")
    check("Ctrl+Y redoes it", text_of(win) == orig + "zeta", text_of(win))
    press("ctrl+z", "ctrl+shift+z")
    check("Ctrl+Shift+Z redoes it too", text_of(win) == orig + "zeta", text_of(win))
    saved = orig + "zeta"
    press("ctrl+s")
    check("Ctrl+S saves the file", spin(lambda: read("local", "notes.txt") == saved, 5)
          and not win.buffer.get_modified(), read("local", "notes.txt"))
    press("ctrl+Home")
    typed("!")
    press("ctrl+z")
    check("an edit undone back to the save: nothing to save", text_of(win) == saved
          and not win.buffer.get_modified(), (text_of(win), win.buffer.get_modified()))

    press("ctrl+a", "ctrl+c")
    check("Ctrl+A, Ctrl+C: another app pastes the whole text", clip_read() == saved)
    press("ctrl+Home", "shift+End", "ctrl+x")
    check("Ctrl+X cuts the selection to the clipboard", clip_read() == "alpha beta"
          and text_of(win) == saved[len("alpha beta"):], text_of(win))
    press("ctrl+v")
    check("Ctrl+V pastes it back", text_of(win) == saved, text_of(win))
    owner = clip_own("from another app")
    try:
        press("ctrl+End", "ctrl+v")
        check("Ctrl+V pastes what another app copied", text_of(win) == saved + "from another app", text_of(win))
        press("ctrl+z")
        check("Ctrl+Z undoes the paste", text_of(win) == saved, text_of(win))
    finally:
        owner.kill()
    press("ctrl+Home", "shift+End", "ctrl+Insert")
    check("Ctrl+Insert copies", clip_read() == "alpha beta")
    press("End", "shift+Insert")
    check("Shift+Insert pastes", text_of(win).startswith("alpha betaalpha beta\n"), text_of(win))
    press("ctrl+BackSpace")
    check("Ctrl+Backspace deletes the word before the cursor", text_of(win).startswith("alpha betaalpha \n"),
          text_of(win))
    press("ctrl+z", "ctrl+z")
    check("... and both undo", text_of(win) == saved, text_of(win))

    # line commands
    press("ctrl+Home", "ctrl+d")
    check("Ctrl+D duplicates the line", text_of(win) == "alpha beta\n" + saved, text_of(win))
    press("ctrl+z", "ctrl+shift+k")
    check("Ctrl+Shift+K deletes the line", text_of(win) == saved[len("alpha beta\n"):], text_of(win))
    press("ctrl+z", "ctrl+Home", "alt+Down")
    check("Alt+Down moves the line down", text_of(win).startswith("gamma delta\nalpha beta\n"), text_of(win))
    press("alt+Up")
    check("Alt+Up moves it back", text_of(win) == saved, text_of(win))
    press("ctrl+a", "Tab")
    lines = text_of(win).split("\n")
    check("Tab indents the selected lines", all(ln.startswith((" ", "\t")) for ln in lines if ln), lines)
    press("shift+Tab")
    check("Shift+Tab unindents them", text_of(win) == saved, text_of(win))
    press("ctrl+z", "ctrl+z")
    check("... and Ctrl+Z, Ctrl+Z indents and unindents them again", text_of(win) == saved, text_of(win))

    # the find box
    press("ctrl+Home", "ctrl+f")
    check("Ctrl+F opens the find box, over the text in the window",
          spin(lambda: win.find_revealer.get_child_revealed(), 2) and win.find_revealer.get_parent() is win.text_side)
    check("... with the word at the cursor to find", win.search_entry.get_text() == "alpha",
          win.search_entry.get_text())
    check("... and the focus", focus_in(win, win.search_entry), win.get_focus())
    check("... the replace row hidden", not win.replace_entry.get_mapped())
    spin(lambda: win.count_label.get_text() == "1 of 2", 2)
    check("... the count: 1 of 2", win.count_label.get_text() == "1 of 2", win.count_label.get_text())
    press("Return")
    check("Enter: the next match", selected(win) == "alpha" and cursor_line(win) == 2, cursor_line(win))
    press("shift+Return")
    check("Shift+Enter: the previous one", selected(win) == "alpha" and cursor_line(win) == 0, cursor_line(win))
    press("ctrl+a")
    typed("gam")
    check("typing searches as it goes", selected(win) == "gam" and cursor_line(win) == 1,
          (win.search_entry.get_text(), selected(win)))
    press("ctrl+a")
    typed("ALPHA")
    press("alt+c")
    spin(lambda: win.count_label.get_text() == "No results", 2)
    check("Alt+C: match case", win.case_btn.get_active() and win.count_label.get_text() == "No results",
          win.count_label.get_text())
    press("alt+c", "alt+w", "alt+r")
    check("Alt+W, Alt+R: whole word, regular expression", win.word_btn.get_active() and win.regex_btn.get_active())
    press("alt+w", "alt+r", "ctrl+a")
    typed("alpha")
    press("Escape")
    check("Escape closes the find box and goes back to the text",
          spin(lambda: not win.find_revealer.get_child_revealed(), 2) and win.get_focus() is win.view,
          win.get_focus())
    check("... and the matches are no longer marked", not win.search_context.get_highlight())
    press("ctrl+Home", "F3", "F3")
    check("F3: the next match from the text", selected(win) == "alpha" and cursor_line(win) == 2, cursor_line(win))
    press("shift+F3")
    check("Shift+F3: the previous one", selected(win) == "alpha" and cursor_line(win) == 0, cursor_line(win))

    press("ctrl+h")
    check("Ctrl+H opens the box with the replace row",
          spin(lambda: win.find_revealer.get_child_revealed(), 2) and win.replace_entry.get_mapped())
    check("... and goes to the replacement (the selection is what to find)",
          focus_in(win, win.replace_entry) and win.search_entry.get_text() == "alpha", win.get_focus())
    typed("ALPHA")
    press("Return")
    check("Enter in the replacement replaces this match", text_of(win).count("ALPHA") == 1
          and text_of(win).startswith("ALPHA beta"), text_of(win))
    check("... and goes to the next one", selected(win) == "alpha" and cursor_line(win) == 2,
          (selected(win), cursor_line(win)))
    press("ctrl+alt+Return")
    check("Ctrl+Alt+Enter replaces all", "alpha" not in text_of(win) and text_of(win).count("ALPHA") == 2,
          text_of(win))
    press("Escape", "ctrl+z")
    check("Escape, Ctrl+Z: replace all is one undo", text_of(win).count("ALPHA") == 1, text_of(win))
    press("ctrl+z")
    check("... and the single replace one more", text_of(win) == saved, text_of(win))
    press("ctrl+h")
    press("ctrl+h")
    check("Ctrl+H again keeps the box open", win.find_revealer.get_reveal_child())
    press("ctrl+f")
    check("Ctrl+F from the box keeps the replace row (as in VS Code)", win.replace_entry.get_mapped()
          and focus_in(win, win.search_entry), win.get_focus())
    click(win.replace_toggle)
    check("the arrow hides the replace row", not win.replace_entry.get_mapped())
    press("Escape")

    # go to line, zoom
    press("ctrl+g")
    check("Ctrl+G asks for a line", spin(lambda: focus_in(win, win.goto_entry), 2), win.get_focus())
    typed("3")
    press("Return")
    check("... and goes there", cursor_line(win) == 2 and win.get_focus() is win.view, (cursor_line(win), win.get_focus()))
    press("ctrl+equal")
    check("Ctrl+= zooms in", win._zoom > 1)
    press("ctrl+minus", "ctrl+minus")
    check("Ctrl+- zooms out", win._zoom < 1)
    press("ctrl+0")
    check("Ctrl+0 resets the zoom", win._zoom == 1)

    # closing with unsaved changes
    press("ctrl+s")
    spin(lambda: not win.buffer.get_modified(), 5)
    press("ctrl+Home")
    typed("x")
    press("ctrl+w")
    check("Ctrl+W with unsaved changes asks first", spin(lambda: win.get_visible_dialog() is not None, 3)
          and win in app.get_windows())
    press("Escape")
    check("... Escape: the editor stays, with the change", spin(lambda: win.get_visible_dialog() is None, 3)
          and win in app.get_windows() and text_of(win).startswith("x"))
    press("ctrl+q")
    main = app.window
    check("Ctrl+Q with unsaved changes asks first", spin(lambda: main.get_visible_dialog() is not None, 3)
          and win in app.get_windows())
    X.focus(xid(main))
    press("Escape")
    check("... Escape: nothing is closed", spin(lambda: main.get_visible_dialog() is None, 3)
          and win in app.get_windows() and main in app.get_windows())
    focus(win)
    press("ctrl+z")
    check("Ctrl+Z back to the saved text: nothing to save", text_of(win) == saved and not win.buffer.get_modified(),
          (text_of(win), win.buffer.get_modified()))
    press("ctrl+w")
    check("Ctrl+W then closes it at once", closed(app, win))


def server_file(app, page):
    win = open_editor(app, page, page.remote_pane, "script.py")
    check("script.py (on the server) opens in the editor", win is not None)
    if win is None:
        return
    orig = FILES["remote", "script.py"]
    press("ctrl+slash")
    check("Ctrl+/ comments the line", text_of(win).startswith("# def f():"), text_of(win))
    press("ctrl+slash")
    check("... and uncomments it", text_of(win) == orig, text_of(win))
    press("ctrl+End")
    typed("print(f())\n")
    press("ctrl+s")
    want = orig + "print(f())\n"
    check("Ctrl+S saves it on the server", spin(lambda: read("remote", "script.py") == want, 10),
          read("remote", "script.py"))
    check("... and it shows as saved", spin(lambda: not win.buffer.get_modified(), 5))
    press("ctrl+w")
    check("Ctrl+W closes it", closed(app, win))


def table(app, page):
    win = open_editor(app, page, page.local_pane, "data.csv")
    check("data.csv opens as a table", win is not None and win.mode == "view")
    if win is None:
        return
    orig = FILES["local", "data.csv"]

    def cell(value):
        return next((w for w in descendants(win.structure)
                     if isinstance(w, Gtk.Label) and w.get_text() == value and w.get_mapped()), None)
    spin(lambda: cell("apple") is not None, 5)
    target = cell("7")
    check("the table shows the cells", target is not None)
    if target is None:
        return
    click(target, double=True)
    check("a double-click edits the cell", spin(lambda: isinstance(win.get_focus(), Gtk.Text), 3), win.get_focus())
    press("ctrl+a")
    typed("5")
    press("Return")
    check("Enter sets it in the text", spin(lambda: text_of(win) == orig.replace("apple,7", "apple,5"), 3),
          text_of(win))
    check("... and the table", spin(lambda: cell("5") is not None, 3))
    press("ctrl+z")
    check("Ctrl+Z in the table undoes the edit", text_of(win) == orig, (text_of(win), win.get_focus()))
    press("ctrl+y")
    check("Ctrl+Y in the table redoes it", text_of(win) == orig.replace("apple,7", "apple,5"), text_of(win))
    press("ctrl+s")
    check("Ctrl+S in the table saves", spin(lambda: read("local", "data.csv") == text_of(win), 5))
    press("ctrl+f")
    check("Ctrl+F in the table shows the text with the find box",
          win.mode == "split" and spin(lambda: win.find_revealer.get_child_revealed(), 2)
          and focus_in(win, win.search_entry))
    check("... for this time only", tf.CSV not in (app.window.settings["editor_view_modes"] or {}),
          app.window.settings["editor_view_modes"])
    press("Escape", "ctrl+w")
    check("Ctrl+W closes it", closed(app, win))


def markdown(app, page):
    win = open_editor(app, page, page.local_pane, "readme.md")
    check("readme.md opens with its preview", win is not None and win.mode == "split")
    if win is None:
        return
    orig = FILES["local", "readme.md"]

    def task():
        return next((w for w in descendants(win.structure)
                     if isinstance(w, Gtk.CheckButton) and w.has_css_class("md-task") and w.get_mapped()), None)
    spin(lambda: task() is not None, 5)
    check("the preview shows the task boxes", task() is not None)
    if task() is None:
        return
    click(task())
    check("ticking a task in the preview changes the text", spin(lambda: "- [x] task one" in text_of(win), 3),
          text_of(win))
    press("ctrl+z")
    check("Ctrl+Z (focus in the preview) undoes it", text_of(win) == orig, (text_of(win), win.get_focus()))
    press("ctrl+shift+z")
    check("Ctrl+Shift+Z (focus in the preview) redoes it", "- [x] task one" in text_of(win), text_of(win))
    press("ctrl+z")
    press("ctrl+1")
    check("Ctrl+1: text only, with the focus", win.mode == "text" and win.get_focus() is win.view)
    press("ctrl+End")
    typed("bold")
    press("ctrl+shift+Left", "ctrl+b")
    check("Ctrl+B makes the selection bold", text_of(win).endswith("**bold**"), text_of(win))
    press("ctrl+z", "ctrl+z")
    press("ctrl+2")
    check("Ctrl+2: text and preview", win.mode == "split")
    check("everything undone: nothing to save", text_of(win) == orig and not win.buffer.get_modified(),
          text_of(win))
    press("ctrl+w")
    check("Ctrl+W closes it", closed(app, win))


def function_keys(app, page):
    """The function key bar over the tabs, and the keys themselves."""
    win, lp, rp = app.window, page.local_pane, page.remote_pane
    check("the function key bar is over the tabs", win.fkey_bar.get_mapped()
          and win.fkey_bar.compute_bounds(win)[1].get_y() < win.tab_bar.compute_bounds(win)[1].get_y())
    tips = {action: b.get_tooltip_text() for action, (b, _i, _k) in win._fkey_buttons.items()}
    check("its buttons say their key", tips["rename"] == "Rename (F2)" and tips["properties"] == "Properties (F9)",
          tips)
    focus(win)
    rp.focus_list()                     # the active pane is the one with the focus
    spin(lambda: page.active_pane is rp, 3)
    check("Copy and Move point the way the files go: from the server, left",
          win._fkey_buttons["move"][1].get_icon_name() == "anyscp-move-to-left-symbolic"
          and "to the left (F5)" in win._fkey_buttons["transfer"][0].get_tooltip_text())
    lp.focus_list()
    lp.select_names({"notes.txt"})
    spin(lambda: page.active_pane is lp, 3)
    check("... from this computer, right", win._fkey_buttons["move"][1].get_icon_name()
          == "anyscp-move-to-right-symbolic" and "to the right (F5)" in win._fkey_buttons["transfer"][0]
          .get_tooltip_text(), win._fkey_buttons["transfer"][0].get_tooltip_text())

    def asking():                       # a dialog, with the focus in its field
        return win.get_visible_dialog() is not None and isinstance(win.get_focus(), Gtk.Text)
    press("F7")
    check("F7 asks for a new folder's name", spin(asking, 3))
    typed("made-by-f7")
    press("Return")
    check("... and makes it", spin(lambda: os.path.isdir(os.path.join(D["local"], "made-by-f7")), 5))
    spin(lambda: "made-by-f7" in {e.name for e in lp.entries}, 5)
    lp.select_names({"made-by-f7"})
    pump(0.3)
    click(win._fkey_buttons["rename"][0])
    check("the Rename button asks for the new name", spin(asking, 3))
    press("ctrl+a")
    typed("renamed")
    press("Return")
    check("... and renames it", spin(lambda: os.path.isdir(os.path.join(D["local"], "renamed")), 5))


def scenario(app):
    win = app.window
    site = new_site(name="Test server", host="127.0.0.1", port=INFO["port"], user="tester", auth="password",
                    remote_dir="/", local_dir=D["local"], save_password=False)
    site["_password"] = "secret"
    win.open_session(site)
    page = win.current_page()
    ok = spin(lambda: page.session.state == "connected" and page.remote_pane.path == "/"
              and "script.py" in {e.name for e in page.remote_pane.entries}
              and "notes.txt" in {e.name for e in page.local_pane.entries}, 30)
    check("connects and lists the files", ok, page.session.error or page.session.state)
    if not ok:
        return
    for part in (function_keys, plain_text, server_file, table, markdown):
        try:
            part(app, page)
        except Exception:  # noqa: BLE001
            traceback.print_exc()
            check(f"{part.__name__} ran", False)


class App(AnySCPApplication):
    def __init__(self):
        super().__init__()
        self.set_flags(Gio.ApplicationFlags.NON_UNIQUE)


def main():
    app = App()

    def go():
        try:
            scenario(app)
        except Exception:  # noqa: BLE001
            traceback.print_exc()
            check("scenario ran", False)
        from anyscp.ui.editor import EditorWindow
        for w in app.get_windows():
            if isinstance(w, EditorWindow):
                w.force_close()
        for page in app.window.pages():
            page.shutdown()
        app.quit()
        return False

    app.connect("activate", lambda *_a: GLib.timeout_add(800, go))
    try:
        app.run([])
    finally:
        SERVER.terminate()
    failed = [n for n, ok in RESULTS if not ok]
    print(f"\n{len(RESULTS) - len(failed)} passed, {len(failed)} failed", flush=True)
    shutil.rmtree(BASE, ignore_errors=True)
    sys.exit(1 if failed or not RESULTS else 0)


main()
