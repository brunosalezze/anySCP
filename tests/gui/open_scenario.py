# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 anySCP contributors
""""Open With Default App", the same way on Linux and on Windows.

The real application, a throwaway SFTP server (sftp_server.py) and a
stand-in default app (fake_default_app.py) for *.anyscptest files, registered
on Windows in this user's file types (HKCU\\Software\\Classes, removed
afterwards) and on Linux in throwaway XDG folders.  Files go through the
system's own launcher: cmd.exe and ShellExecute on Windows, xdg-open (the
AppImage) or GTK (from source) on Linux.

Server files are downloaded to the system's temporary folder (anySCP-edit)
and opened from there; local files are opened where they are.  The stand-in reports the path it got,
whether the file was there with its content, and its environment, then edits
and saves the file: a server file's change must reach the server.  The names
hold characters that cmd.exe or a shell would take as commands, escapes or
variables (& ^ % ; , = ! and spaces).

Linux, from the source tree:
    xvfb-run -a dbus-run-session -- python3 tests/gui/open_scenario.py [--bundled]
--bundled: anySCP gets the environment the AppImage's AppRun sets, and the
default app must get the original one back (as it does from xdg-open).

Windows, with the Python of an anySCP package, in the desktop the monitors
show (an SSH login has none: see win_runner.py):
    <package>\\runtime\\bin\\python.exe -s tests\\gui\\open_scenario.py
It sets up the environment anySCP.exe sets (packaging/windows/launcher.c).
Shell error boxes about the files ("Windows cannot find ...") fail the test
and are closed.

Prints each check; the exit code is 0 when all passed.  --keep keeps the work
folder.

Inside the Microsoft Store package (MSIX), as Invoke-CommandInDesktopPackage
starts a program in it: the package's writes to the registry and to new
folders under %LOCALAPPDATA% are its own, unseen by other programs.  So the
caller makes the work folder, passes it in ANYSCP_OPEN_TEST_BASE, and
registers the stand-in from outside the package before (--register: only
that) and removes it after (--unregister); the run in the package gets
--registered.  ANYSCP_OPEN_TEST_CACHE sets anySCP's cache folder: a new folder
under %LOCALAPPDATA% is where 1.2.0 put the copies, which the package hid.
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
FAKE = os.path.join(HERE, "fake_default_app.py")
WIN = sys.platform == "win32"
BUNDLED = WIN or "--bundled" in sys.argv
KEEP = "--keep" in sys.argv or "ANYSCP_OPEN_TEST_BASE" in os.environ    # (the caller's folder)
REGISTER_ONLY = "--register" in sys.argv or "--unregister" in sys.argv
REGISTERED = "--registered" in sys.argv                                 # by the caller
BASE = os.environ.get("ANYSCP_OPEN_TEST_BASE") or tempfile.mkdtemp(prefix="anyscp-open-")
D = {k: os.path.join(BASE, k) for k in ("remote", "local", "config", "cache", "reports", "xdg-data", "xdg-config")}
if os.environ.get("ANYSCP_OPEN_TEST_CACHE"):
    D["cache"] = os.environ["ANYSCP_OPEN_TEST_CACHE"]
for p in D.values():
    os.makedirs(p, exist_ok=True)

NAMES = ["plain.anyscptest", "with space.anyscptest", "R&D.anyscptest", "a^b.anyscptest",
         "50%OFF%.anyscptest", "semi;comma,eq=.anyscptest", "über (1) !.anyscptest"]
EDIT = "edited by the default app\n"
os.environ["OFF"] = "WRONG"                 # a "%OFF%" in a name must stay as it is


def original(where, name):
    return f"{where} content of {name}\n"


for name in NAMES:
    for where in ("remote", "local"):
        with open(os.path.join(D[where], name), "w", encoding="utf-8", newline="\n") as fh:
            fh.write(original(where, name))

# ---------------------------------------------------------------------------- the launchers' environment
WIN_VARS = ["PATH", "PYTHONHOME", "PYTHONNOUSERSITE", "PYTHONPATH", "PYTHONSTARTUP", "PYTHONUTF8",
            "GI_TYPELIB_PATH", "XDG_DATA_DIRS", "GSETTINGS_SCHEMA_DIR", "GSETTINGS_BACKEND",
            "GDK_PIXBUF_MODULE_FILE", "FONTCONFIG_FILE"]
APPRUN_VARS = ["PATH", "PYTHONHOME", "PYTHONPATH", "PYTHONNOUSERSITE", "PYTHONSTARTUP", "PYTHONSAFEPATH",
               "GI_TYPELIB_PATH", "XDG_DATA_DIRS", "GSETTINGS_SCHEMA_DIR", "GDK_PIXBUF_MODULE_FILE",
               "GIO_MODULE_DIR", "GIO_EXTRA_MODULES", "FONTCONFIG_FILE", "FONTCONFIG_PATH", "XLOCALEDIR",
               "XKB_CONFIG_ROOT", "GTK_PATH", "GTK_EXE_PREFIX", "GTK_DATA_PREFIX", "GSETTINGS_BACKEND",
               "GSK_RENDERER"]
LAUNCHER_VARS = WIN_VARS if WIN else APPRUN_VARS


def set_launcher_env(values):
    """Set the values as the launchers do, keeping each value they replace as
    ANYSCP_ORIG_<name> and listing the ones that were not set in
    ANYSCP_UNSET_VARS (what compat.host_env() gives back)."""
    unset = []
    for name in LAUNCHER_VARS:
        old = os.environ.get(name)
        if old:
            os.environ["ANYSCP_ORIG_" + name] = old
        else:
            unset.append(name)
    for name, value in values.items():
        if value is None:
            os.environ.pop(name, None)
        else:
            os.environ[name] = value
    os.environ["ANYSCP_UNSET_VARS"] = ";".join(unset) if WIN else "".join(":" + n for n in unset)


def windows_launcher_values():
    """packaging/windows/launcher.c, for this package's runtime."""
    rt = sys.prefix
    msys2 = os.path.isfile(os.path.join(rt, "bin", "pythonw.exe"))
    tree = rt if msys2 else os.path.join(rt, "Library")
    path = os.environ.get("PATH", "")
    return {
        "PATH": (os.path.join(rt, "bin") + ";" + path) if msys2 else
        ";".join([os.path.join(rt, "Library", "bin"), rt, os.path.join(rt, "DLLs"), path]),
        "PYTHONHOME": rt, "PYTHONNOUSERSITE": "1", "PYTHONPATH": None, "PYTHONSTARTUP": None, "PYTHONUTF8": "1",
        "GI_TYPELIB_PATH": os.path.join(tree, "lib", "girepository-1.0"),
        "XDG_DATA_DIRS": os.path.join(tree, "share"),
        "GSETTINGS_SCHEMA_DIR": os.path.join(tree, "share", "glib-2.0", "schemas"),
        "GSETTINGS_BACKEND": "memory",
        "GDK_PIXBUF_MODULE_FILE": os.path.join(tree, "lib", "gdk-pixbuf-2.0", "2.10.0", "loaders.cache"),
        "FONTCONFIG_FILE": os.path.join(tree, "etc", "fonts", "fonts.conf"),
    }


def apprun_values():
    """What packaging/appimage/AppRun sets, with values this process (already
    running from the source tree) keeps working with: the default app must
    not get them."""
    bundle = "/nonexistent-anyscp-bundle"
    return {"PATH": f"{bundle}/bin:" + os.environ.get("PATH", ""), "PYTHONHOME": bundle, "PYTHONNOUSERSITE": "1",
            "XDG_DATA_DIRS": f"{bundle}/share:" + os.environ.get("XDG_DATA_DIRS", "/usr/local/share:/usr/share"),
            "GI_TYPELIB_PATH": f"{bundle}/lib/girepository-1.0", "GSETTINGS_BACKEND": "memory",
            "GSK_RENDERER": "ngl", "XLOCALEDIR": "/usr/share/X11/locale", "FONTCONFIG_FILE": "/etc/fonts/fonts.conf"}


def leaked(env):
    """Launcher variables whose value in the default app is not the original."""
    bad = {}
    for name in LAUNCHER_VARS:
        want, got = os.environ.get("ANYSCP_ORIG_" + name), env.get(name)
        if got != want:
            bad[name] = got
    bad.update({k: v for k, v in env.items() if k.startswith("ANYSCP_ORIG_") or k == "ANYSCP_UNSET_VARS"})
    return bad


SERVER_ENV = dict(os.environ)                 # the server: this Python, as started
if WIN:
    set_launcher_env(windows_launcher_values())

# ---------------------------------------------------------------------------- the stand-in default app
if WIN:
    import winreg
    _PYW = os.path.join(os.path.dirname(sys.executable), "pythonw.exe")
    _KEYS = [r"Software\Classes\.anyscptest", r"Software\Classes\anySCP.OpenTest",
             r"Software\Classes\anySCP.OpenTest\shell", r"Software\Classes\anySCP.OpenTest\shell\open",
             r"Software\Classes\anySCP.OpenTest\shell\open\command"]

    def register():
        py = _PYW if os.path.exists(_PYW) else sys.executable
        values = {_KEYS[0]: "anySCP.OpenTest", _KEYS[1]: "anySCP open test file",
                  _KEYS[4]: f'"{py}" -I "{FAKE}" "{D["reports"]}" "%1"'}
        for key in _KEYS:
            with winreg.CreateKey(winreg.HKEY_CURRENT_USER, key) as k:
                if key in values:
                    winreg.SetValueEx(k, "", 0, winreg.REG_SZ, values[key])

    def unregister():
        for key in reversed(_KEYS):
            try:
                winreg.DeleteKey(winreg.HKEY_CURRENT_USER, key)
            except OSError:
                pass
else:
    def _exec_arg(arg):                       # Desktop Entry quoting
        if not any(c in arg for c in ' \t\n"\'\\><~|&;$*?#()`'):
            return arg
        return '"' + "".join("\\" + c if c in '"`$\\' else c for c in arg) + '"'

    def register():
        apps = os.path.join(D["xdg-data"], "applications")
        os.makedirs(apps)
        command = " ".join(_exec_arg(a) for a in (sys.executable, "-I", FAKE, D["reports"]))
        with open(os.path.join(apps, "anyscp-open-test.desktop"), "w", encoding="utf-8") as fh:
            fh.write("[Desktop Entry]\nType=Application\nName=anySCP open test\nNoDisplay=true\n"
                     f"Exec={command.replace('%', '%%')} %f\nMimeType=text/plain;application/octet-stream;\n")
        with open(os.path.join(D["xdg-config"], "mimeapps.list"), "w", encoding="utf-8") as fh:
            fh.write("[Default Applications]\ntext/plain=anyscp-open-test.desktop\n"
                     "application/octet-stream=anyscp-open-test.desktop\n")
        os.environ["XDG_DATA_HOME"] = D["xdg-data"]
        os.environ["XDG_CONFIG_HOME"] = D["xdg-config"]

    def unregister():
        pass

if REGISTER_ONLY:
    (register if "--register" in sys.argv else unregister)()
    sys.exit(0)

# ---------------------------------------------------------------------------- the server
INFO_PATH = os.path.join(BASE, "server.json")
SERVER = subprocess.Popen([sys.executable, "-s", os.path.join(HERE, "sftp_server.py"), D["remote"], "tester",
                           "secret", INFO_PATH], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                          env=SERVER_ENV, creationflags=0x08000000 if WIN else 0)
for _ in range(200):
    if os.path.exists(INFO_PATH) and os.path.getsize(INFO_PATH):
        break
    time.sleep(0.1)
with open(INFO_PATH, encoding="utf-8") as fh:
    INFO = json.load(fh)
os.environ.update(ANYSCP_CONFIG_DIR=D["config"], ANYSCP_CACHE_DIR=D["cache"], ANYSCP_NO_KEYRING="1")
with open(os.path.join(D["config"], "known_hosts"), "w", encoding="utf-8") as fh:
    fh.write(INFO["known_hosts"] + "\n")
if not REGISTERED:
    register()
sys.path.insert(0, REPO)

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Gio, GLib

from anyscp import compat
from anyscp.app import AnySCPApplication
from anyscp.config import new_site

RESULTS = []


def check(name, ok, detail=""):
    RESULTS.append((name, bool(ok)))
    print(("PASS " if ok else "FAIL ") + name + (f"  -- {detail}" if detail and not ok else ""), flush=True)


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


def names(pane):
    return {e.name for e in pane.entries}


def info_of(pane, name):
    return next(e for e in pane.entries if e.name == name)


def same_path(a, b):
    norm = (lambda p: os.path.normcase(os.path.normpath(p))) if WIN else os.path.normpath
    return norm(a) == norm(b)


def read(path):
    try:
        with open(path, encoding="utf-8", newline="") as fh:
            return fh.read()
    except OSError as exc:
        return repr(exc)


def read_report(path):
    """A report, once readable: on Windows a scanner may still hold the file
    for a moment after the stand-in renamed it into place."""
    for _ in range(50):
        try:
            with open(path, encoding="utf-8") as fh:
                return json.load(fh)
        except PermissionError:
            time.sleep(0.1)
    with open(path, encoding="utf-8") as fh:
        return json.load(fh)


def reports():
    return {n for n in os.listdir(D["reports"]) if n.endswith(".json")}


def error_boxes(close=False):
    """Windows: shell error boxes ("Windows cannot find ...") about our files."""
    if not WIN:
        return []
    import ctypes
    from ctypes import wintypes
    user32 = ctypes.WinDLL("user32")
    found = []

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def each(hwnd, _lparam):
        cls, title = ctypes.create_unicode_buffer(64), ctypes.create_unicode_buffer(1024)
        user32.GetClassNameW(hwnd, cls, 64)
        user32.GetWindowTextW(hwnd, title, 1024)
        text = title.value.lower()
        if cls.value == "#32770" and user32.IsWindowVisible(hwnd) and (BASE.lower() in text or "anyscptest" in text):
            found.append(title.value)
            if close:
                user32.PostMessageW(hwnd, 0x0010, 0, 0)          # WM_CLOSE
        return True
    user32.EnumWindows(each, 0)
    return found


def scenario(app):
    win = app.window
    win.set_default_size(1300, 800)
    site = new_site(name="Test server", host="127.0.0.1", port=INFO["port"], user="tester", auth="password",
                    remote_dir="/", local_dir=D["local"], save_password=False)
    site["_password"] = "secret"
    win.open_session(site)
    page = win.current_page()
    ok = spin(lambda: page.session.state == "connected" and page.remote_pane.path == "/"
              and set(NAMES) <= names(page.remote_pane) and set(NAMES) <= names(page.local_pane), 30)
    check("connects and lists the test files on both sides", ok, page.session.error or page.session.state)
    if not ok:
        return
    if BUNDLED and not WIN:
        set_launcher_env(apprun_values())
    if BUNDLED:
        check("anySCP runs with its launcher's environment", compat.is_bundled())
    rp, lp = page.remote_pane, page.local_pane
    if WIN:
        import ctypes
        size = ctypes.c_uint32(0)
        ctypes.windll.kernel32.GetCurrentPackageFamilyName(ctypes.byref(size), None)
        family = ctypes.create_unicode_buffer(max(size.value, 1))
        in_package = ctypes.windll.kernel32.GetCurrentPackageFamilyName(ctypes.byref(size), family) == 0
        print(f"package: {family.value if in_package else '(none)'}; cache folder: {D['cache']}", flush=True)
    edit_dir = compat.private_temp_dir("anySCP-edit")
    summary = []
    for side, pane, where in (("server", rp, "remote"), ("local", lp, "local")):
        for name in NAMES:
            info = info_of(pane, name)
            before = reports()
            page.open_external(pane, info)              # what "Open With Default App" does
            spin(lambda before=before: reports() - before, 12)
            new = sorted(reports() - before)
            report = None
            if new:
                report = read_report(os.path.join(D["reports"], new[0]))
            label = f"{side} file {name!r}"
            check(f"{label}: its default app starts", report is not None)
            if report is None:
                summary.append((side, name, "(not started)"))
                continue
            path = report["argv"][-1] if report["argv"] else ""
            summary.append((side, name, path))
            if side == "server":
                right = os.path.basename(path) == name and same_path(os.path.dirname(os.path.dirname(path)), edit_dir)
            else:
                right = same_path(path, compat.to_native(info.path))
            check(f"{label}: ... with the file's own path", right, path)
            check(f"{label}: ... which holds the file's content",
                  report["exists"] and report.get("content") == original(where, name),
                  report.get("error") or report.get("content"))
            if len(new) > 1:
                check(f"{label}: ... once", False, f"started {len(new)} times")
            if BUNDLED:
                bad = leaked(report["env"])
                check(f"{label}: ... with the original environment", not bad, bad)
            target = os.path.join(D[where], name)
            want = original(where, name) + EDIT
            ok = spin(lambda target=target, want=want: read(target) == want, 12)
            check(f"{label}: ... and its saved change " + ("reaches the server" if side == "server" else "stays"),
                  ok, read(target))
    if WIN:
        boxes = error_boxes(close=True)
        check("no 'Windows cannot find' boxes", not boxes, boxes)
    print("\npaths the default app got:")
    for side, name, path in summary:
        print(f"  {side:6} {name:28} -> {path}")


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
        if not REGISTERED:
            unregister()
        error_boxes(close=True)
    failed = [n for n, ok in RESULTS if not ok]
    print(f"\n{len(RESULTS) - len(failed)} passed, {len(failed)} failed", flush=True)
    if not KEEP:
        try:
            SERVER.wait(10)
        except subprocess.TimeoutExpired:
            pass
        shutil.rmtree(BASE, ignore_errors=True)
    sys.exit(1 if failed or not RESULTS else 0)


main()
