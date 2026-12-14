# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 anySCP contributors
"""The toolbar over the tabs and the right-click menu, on Linux and Windows.

The real application against a throwaway SFTP server (sftp_server.py).  The
toolbar has the right-click menu's commands as icons (not Upload/Download and
Move), with their names and keys in the tooltips; its buttons and the menu's
items are enabled with the active pane's selection.  The menu's items have
the toolbar's icons.  With real pointer input: a right-click on a file opens
the menu, its Rename item closes it and asks for the name (the focus in the
field), and a click on the toolbar's Rename button asks too.

Linux, under Xvfb (XTest):
    xvfb-run -a dbus-run-session -- python3 tests/gui/toolbar_scenario.py
Windows, with the Python of an anySCP package, in the desktop the monitors
show (SetCursorPos, mouse_event; an SSH login has no desktop: win_runner.py):
    <package>\\runtime\\bin\\python.exe -s tests\\gui\\toolbar_scenario.py

--shots DIR saves pictures of the window and of the open menu.  Prints each
check; the exit code is 0 when all passed.
"""

import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import traceback

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(os.path.dirname(HERE))
WIN = sys.platform == "win32"
SHOTS = sys.argv[sys.argv.index("--shots") + 1] if "--shots" in sys.argv else None
BASE = tempfile.mkdtemp(prefix="anyscp-toolbar-")
D = {k: os.path.join(BASE, k) for k in ("remote", "local", "config", "cache")}
for p in D.values():
    os.makedirs(p)
for where, name in (("local", "notes.txt"), ("remote", "script.py")):
    with open(os.path.join(D[where], name), "w", encoding="utf-8") as fh:
        fh.write(f"{name}\n")
os.makedirs(os.path.join(D["local"], "docs"))

if WIN and "GI_TYPELIB_PATH" not in os.environ:
    # the environment the native launcher sets up (conda or MSYS2 layout)
    rt = sys.prefix
    lib = os.path.join(rt, "Library") if os.path.isdir(os.path.join(rt, "Library")) else rt
    os.environ.update({
        "GI_TYPELIB_PATH": os.path.join(lib, "lib", "girepository-1.0"),
        "XDG_DATA_DIRS": os.path.join(lib, "share"),
        "GSETTINGS_SCHEMA_DIR": os.path.join(lib, "share", "glib-2.0", "schemas"),
        "GDK_PIXBUF_MODULE_FILE": os.path.join(lib, "lib", "gdk-pixbuf-2.0", "2.10.0", "loaders.cache"),
        "GSETTINGS_BACKEND": "memory",
    })

INFO_PATH = os.path.join(BASE, "server.json")
SERVER = subprocess.Popen([sys.executable, "-s", os.path.join(HERE, "sftp_server.py"), D["remote"], "tester",
                           "secret", INFO_PATH], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                          creationflags=0x08000000 if WIN else 0)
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
from gi.repository import Gio, GLib, Gtk

from anyscp.app import AnySCPApplication
from anyscp.config import new_site

RESULTS = []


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


def descendants(widget):
    child = widget.get_first_child()
    while child is not None:
        yield child
        yield from descendants(child)
        child = child.get_next_sibling()


# ---------------------------------------------------------------------------- real pointer input

if WIN:
    import ctypes
    from ctypes import wintypes
    gi.require_version("GdkWin32", "4.0")
    from gi.repository import GdkWin32
    user32 = ctypes.windll.user32
    user32.SetCursorPos.argtypes = [ctypes.c_int, ctypes.c_int]
    user32.ClientToScreen.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.POINT)]

    def screen_point(widget):
        native = widget.get_native()        # the window, or a popover (a surface of its own)
        surface = native.get_surface()
        _ok, rect = widget.compute_bounds(native)
        sx, sy = native.get_surface_transform()
        scale = surface.get_scale()
        pt = wintypes.POINT(int((rect.get_x() + rect.get_width() / 2 + sx) * scale),
                            int((rect.get_y() + rect.get_height() / 2 + sy) * scale))
        user32.ClientToScreen(GdkWin32.Win32Surface.get_handle(surface), ctypes.byref(pt))
        return pt.x, pt.y

    def press_button(x, y, right=False):
        user32.SetCursorPos(int(x), int(y))
        pump(0.2)
        down, up = (0x0008, 0x0010) if right else (0x0002, 0x0004)     # MOUSEEVENTF_(RIGHT|LEFT)DOWN/UP
        user32.mouse_event(down, 0, 0, 0, 0)
        pump(0.05)
        user32.mouse_event(up, 0, 0, 0, 0)

    def press_return():
        user32.keybd_event(0x0D, 0, 0, 0)
        user32.keybd_event(0x0D, 0, 2, 0)   # KEYEVENTF_KEYUP

    def press_menu_key():
        user32.keybd_event(0x5D, 0, 0, 0)   # VK_APPS
        user32.keybd_event(0x5D, 0, 2, 0)

    def bring_forward(win):
        pass                                # the first click brings it forward
else:
    gi.require_version("GdkX11", "4.0")
    from gi.repository import GdkX11
    from xpointer import XPointer
    X = XPointer()

    def xid(native):
        return GdkX11.X11Surface.get_xid(native.get_surface())

    def screen_point(widget):
        native = widget.get_native()
        _ok, rect = widget.compute_bounds(native)
        ox, oy = X.origin(xid(native))
        sx, sy = native.get_surface_transform()
        return ox + sx + rect.get_x() + rect.get_width() / 2, oy + sy + rect.get_y() + rect.get_height() / 2

    def press_button(x, y, right=False):
        X.move(x, y)
        pump(0.2)
        X.button(True, 3 if right else 1)
        pump(0.05)
        X.button(False, 3 if right else 1)

    def press_return():
        X.key("Return")

    def press_menu_key():
        X.key("Menu")

    def bring_forward(win):
        X.place(xid(win), 0, 0)
        X.focus(xid(win))


def click(widget, right=False):
    press_button(*screen_point(widget), right=right)
    pump(0.4)


def row_widget(pane, name):
    """The cell of a file's name in a pane's list."""
    for w in descendants(pane.column_view):
        if isinstance(w, Gtk.Label) and w.get_label() == name and w.get_mapped():
            return w
    return None


def save_shot(widget, path):
    snap = Gtk.Snapshot()
    Gtk.WidgetPaintable(widget=widget).snapshot(snap, widget.get_width(), widget.get_height())
    node = snap.to_node()
    if node is not None:
        widget.get_native().get_renderer().render_texture(node, None).save_to_png(path)


# ---------------------------------------------------------------------------- the scenario

def scenario(app):
    win = app.window
    win.set_default_size(1200, 760)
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
    lp, rp = page.local_pane, page.remote_pane
    bar = win._fkey_buttons
    bring_forward(win)
    pump(0.5)

    # The toolbar
    check("the toolbar is over the tabs", win.fkey_bar.get_mapped()
          and win.fkey_bar.compute_bounds(win)[1].get_y() < win.tab_bar.compute_bounds(win)[1].get_y())
    check("it has the right-click menu's commands, without Upload/Download and Move", list(bar) == [
        "open", "edit", "open-external", "rename", "duplicate", "delete", "mkdir", "newfile", "symlink",
        "copy-path", "reveal", "bookmark", "properties"], list(bar))
    check("icons only: no labels", not any(isinstance(w, Gtk.Label) for b in bar.values() for w in descendants(b))
          and all(b.get_icon_name() for b in bar.values()))
    check("the icons are found", all(
        Gtk.IconTheme.get_for_display(win.get_display()).has_icon(b.get_icon_name()) for b in bar.values()),
        [b.get_icon_name() for b in bar.values()
         if not Gtk.IconTheme.get_for_display(win.get_display()).has_icon(b.get_icon_name())])
    tips = {action: b.get_tooltip_text() for action, b in bar.items()}
    check("the tooltips give the names and keys", tips["rename"] == "Rename (F2)"
          and tips["properties"] == "Properties (F9)" and tips["newfile"] == "New File (Shift+F4)"
          and tips["open-external"] == "Open With Default App", tips)

    def sensitive(*names):
        return {n: bar[n].get_sensitive() for n in names}

    lp.focus_list()
    spin(lambda: page.active_pane is lp, 3)
    lp.selection.unselect_all()
    pump(0.2)
    check("nothing selected: the commands for files are off, New Folder is on",
          sensitive("open", "edit", "rename", "delete", "mkdir", "reveal")
          == {"open": False, "edit": False, "rename": False, "delete": False, "mkdir": True, "reveal": True},
          sensitive("open", "edit", "rename", "delete", "mkdir", "reveal"))
    lp.select_names({"notes.txt"})
    pump(0.2)
    check("a file selected: the toolbar follows the pane's commands", all(
        bar[n].get_sensitive() == lp.actions.lookup_action(n).get_enabled() for n in bar)
        and sensitive("open", "edit", "open-external", "rename", "delete", "symlink")
        == {"open": True, "edit": True, "open-external": True, "rename": True, "delete": True, "symlink": False},
        sensitive("open", "edit", "open-external", "rename", "delete", "symlink"))
    lp.select_names({"docs"})
    pump(0.2)
    check("a folder selected: Edit and Open With Default App are off",
          sensitive("open", "edit", "open-external", "rename")
          == {"open": True, "edit": False, "open-external": False, "rename": True},
          sensitive("open", "edit", "open-external", "rename"))
    rp.focus_list()
    rp.select_names({"script.py"})
    spin(lambda: page.active_pane is rp, 3)
    pump(0.2)
    check("the server pane: a link can be made, nothing shown in the file manager",
          sensitive("symlink", "reveal") == {"symlink": True, "reveal": False}, sensitive("symlink", "reveal"))

    # The right-click menu
    def menu_items(pane):
        return {b.get_child().get_last_child().get_label(): b for b in descendants(pane.context_menu)
                if isinstance(b, Gtk.Button) and b.has_css_class("menu-command")}

    def icon_of(item):
        return item.get_child().get_first_child().get_icon_name()
    items = menu_items(lp)
    check("the menu's items have icons", len(items) == 14 and all(icon_of(b) for b in items.values()),
          sorted(items))
    check("the same icons as the toolbar", all(
        icon_of(items[label]) == bar[action].get_icon_name()
        for label, action in (("Open", "open"), ("Rename…", "rename"), ("New File…", "newfile"),
                              ("Show in File Manager", "reveal"), ("Properties", "properties"))))
    check("the local menu: Upload, Move, no symbolic link", "Upload" in items and "Move to Other Side" in items
          and "New Symbolic Link…" not in items)
    ritems = menu_items(rp)
    check("the server menu: Download and New Symbolic Link, not Show in File Manager",
          "Download" in ritems and "New Symbolic Link…" in ritems and "Show in File Manager" not in ritems
          and "Upload" not in ritems)
    lp.focus_list()
    lp.selection.unselect_all()
    spin(lambda: page.active_pane is lp, 3)
    pump(0.2)
    check("menu items follow the selection: nothing selected",
          not items["Rename…"].get_sensitive() and items["New Folder…"].get_sensitive())

    # With the real pointer: right-click a file, choose Rename…
    def asking():                       # a dialog, with the focus in its field
        return win.get_visible_dialog() is not None and isinstance(win.get_focus(), Gtk.Text)

    def answer(text):
        field = win.get_focus()
        field.set_text(text)
        pump(0.2)
        press_return()

    row = row_widget(lp, "notes.txt")
    check("the file's row is shown", row is not None)
    click(row, right=True)
    check("a right-click opens the menu", spin(lambda: lp.context_menu.get_mapped(), 3))
    check("... with the file selected", [i.name for i in lp.get_selected_infos()] == ["notes.txt"],
          [i.name for i in lp.get_selected_infos()])
    pump(0.5)                           # (laid out)
    check("... its items enabled for it", items["Rename…"].get_sensitive() and items["Edit"].get_sensitive()
          and items["Open With Default App"].get_sensitive())
    if SHOTS:
        os.makedirs(SHOTS, exist_ok=True)
        save_shot(win, os.path.join(SHOTS, "window.png"))
        save_shot(lp.context_menu, os.path.join(SHOTS, "menu.png"))
    if not WIN:
        # Under Xvfb, without a window manager, the clicks that follow a real
        # right-click's menu are lost (1.2.0's menu too): open it again with
        # the Menu key.
        lp.context_menu.popdown()
        pump(0.3)
        bring_forward(win)
        lp.focus_list()
        press_menu_key()
        check("the Menu key opens the menu", spin(lambda: lp.context_menu.get_mapped(), 3))
        pump(0.5)
    click(items["Rename…"])
    check("its Rename item closes the menu and asks, the focus in the field",
          spin(lambda: asking() and not lp.context_menu.get_visible(), 5),
          (win.get_visible_dialog(), win.get_focus(), lp.context_menu.get_visible()))
    if asking():
        answer("renamed.txt")
        check("... and renames the file", spin(lambda: os.path.isfile(os.path.join(D["local"], "renamed.txt")), 5))

    # With the real pointer: the toolbar's Rename button
    spin(lambda: "renamed.txt" in {e.name for e in lp.entries}, 5)
    lp.focus_list()
    lp.select_names({"renamed.txt"})
    pump(0.3)
    click(bar["rename"])
    check("the toolbar's Rename button asks for the name", spin(asking, 5),
          (win.get_visible_dialog(), win.get_focus()))
    if asking():
        answer("renamed-again.txt")
        check("... and renames the file",
              spin(lambda: os.path.isfile(os.path.join(D["local"], "renamed-again.txt")), 5))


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
    try:
        SERVER.wait(10)
    except subprocess.TimeoutExpired:
        pass
    shutil.rmtree(BASE, ignore_errors=True)
    sys.exit(1 if failed or not RESULTS else 0)


main()
