# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 anySCP contributors
"""Move and click the X11 pointer, press keys (XTest), and place and focus
windows, with ctypes.

For GUI tests under Xvfb, where there is neither a user nor a window manager.
"""

import ctypes

MODIFIERS = {"ctrl": "Control_L", "shift": "Shift_L", "alt": "Alt_L", "super": "Super_L"}


class XPointer:
    def __init__(self):
        self.x11 = ctypes.CDLL("libX11.so.6")
        self.xtst = ctypes.CDLL("libXtst.so.6")
        self.x11.XOpenDisplay.restype = ctypes.c_void_p
        self.x11.XOpenDisplay.argtypes = [ctypes.c_char_p]
        self.x11.XDefaultRootWindow.restype = ctypes.c_ulong
        self.x11.XDefaultRootWindow.argtypes = [ctypes.c_void_p]
        for fn in (self.x11.XFlush, self.x11.XCloseDisplay):
            fn.argtypes = [ctypes.c_void_p]
        self.x11.XSync.argtypes = [ctypes.c_void_p, ctypes.c_int]
        self.x11.XMoveWindow.argtypes = [ctypes.c_void_p, ctypes.c_ulong, ctypes.c_int, ctypes.c_int]
        self.x11.XRaiseWindow.argtypes = [ctypes.c_void_p, ctypes.c_ulong]
        self.x11.XTranslateCoordinates.argtypes = [
            ctypes.c_void_p, ctypes.c_ulong, ctypes.c_ulong, ctypes.c_int, ctypes.c_int,
            ctypes.POINTER(ctypes.c_int), ctypes.POINTER(ctypes.c_int), ctypes.POINTER(ctypes.c_ulong)]
        self.xtst.XTestFakeMotionEvent.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_int,
                                                   ctypes.c_int, ctypes.c_ulong]
        self.xtst.XTestFakeButtonEvent.argtypes = [ctypes.c_void_p, ctypes.c_uint, ctypes.c_int,
                                                   ctypes.c_ulong]
        self.x11.XSetInputFocus.argtypes = [ctypes.c_void_p, ctypes.c_ulong, ctypes.c_int, ctypes.c_ulong]
        self.x11.XStringToKeysym.restype = ctypes.c_ulong
        self.x11.XStringToKeysym.argtypes = [ctypes.c_char_p]
        self.x11.XDisplayKeycodes.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_int),
                                              ctypes.POINTER(ctypes.c_int)]
        self.x11.XGetKeyboardMapping.restype = ctypes.POINTER(ctypes.c_ulong)
        self.x11.XGetKeyboardMapping.argtypes = [ctypes.c_void_p, ctypes.c_ubyte, ctypes.c_int,
                                                 ctypes.POINTER(ctypes.c_int)]
        self.x11.XFree.argtypes = [ctypes.c_void_p]
        self.xtst.XTestFakeKeyEvent.argtypes = [ctypes.c_void_p, ctypes.c_uint, ctypes.c_int, ctypes.c_ulong]
        self.dpy = self.x11.XOpenDisplay(None)
        if not self.dpy:
            raise RuntimeError("cannot open the X display")
        self.root = self.x11.XDefaultRootWindow(self.dpy)
        self._keys = None

    def move(self, x, y):
        self.xtst.XTestFakeMotionEvent(self.dpy, -1, int(x), int(y), 0)
        self.x11.XSync(self.dpy, 0)

    def button(self, pressed: bool, button: int = 1):
        self.xtst.XTestFakeButtonEvent(self.dpy, button, 1 if pressed else 0, 0)
        self.x11.XSync(self.dpy, 0)

    def place(self, xid: int, x: int, y: int):
        self.x11.XMoveWindow(self.dpy, xid, x, y)
        self.x11.XRaiseWindow(self.dpy, xid)
        self.x11.XSync(self.dpy, 0)

    def origin(self, xid: int):
        """Position of a window's top-left corner on the screen."""
        x, y, child = ctypes.c_int(), ctypes.c_int(), ctypes.c_ulong()
        self.x11.XTranslateCoordinates(self.dpy, xid, self.root, 0, 0,
                                       ctypes.byref(x), ctypes.byref(y), ctypes.byref(child))
        return x.value, y.value

    # ------------------------------------------------------------------ keyboard
    def focus(self, xid: int):
        """Give a window the keyboard focus (there is no window manager to)."""
        self.x11.XSetInputFocus(self.dpy, xid, 2, 0)          # RevertToParent, CurrentTime
        self.x11.XSync(self.dpy, 0)

    def _keymap(self):
        """keysym -> (keycode, needs Shift), from the server's keyboard map."""
        if self._keys is None:
            low, high, per = ctypes.c_int(), ctypes.c_int(), ctypes.c_int()
            self.x11.XDisplayKeycodes(self.dpy, ctypes.byref(low), ctypes.byref(high))
            count = high.value - low.value + 1
            syms = self.x11.XGetKeyboardMapping(self.dpy, low.value, count, ctypes.byref(per))
            self._keys = {}
            for level in range(min(2, per.value)):               # a key without Shift first: Xvfb also
                for i in range(count):                           # has keys with only shifted symbols
                    sym = syms[i * per.value + level]
                    if sym and sym not in self._keys:
                        self._keys[sym] = (low.value + i, level == 1)
            self.x11.XFree(syms)
        return self._keys

    def _code(self, keysym: int):
        try:
            return self._keymap()[keysym]
        except KeyError:
            raise ValueError(f"no key for keysym {keysym:#x}") from None

    def _send(self, code: int, pressed: bool):
        self.xtst.XTestFakeKeyEvent(self.dpy, code, 1 if pressed else 0, 0)

    def key(self, combo: str):
        """Press and release a combination: "ctrl+shift+z", "Return", "alt+Up",
        "F3" (X keysym names, with ctrl, shift, alt and super)."""
        *mods, name = combo.split("+") if combo != "+" else ["plus"]
        keysym = self.x11.XStringToKeysym(name.encode())
        if not keysym:
            raise ValueError(f"unknown key {name!r}")
        code, shifted = self._code(keysym)
        held = [self._code(self.x11.XStringToKeysym(MODIFIERS[m].encode()))[0] for m in mods]
        if shifted and "shift" not in mods:
            held.append(self._code(self.x11.XStringToKeysym(b"Shift_L"))[0])
        for c in held:
            self._send(c, True)
        self._send(code, True)
        self._send(code, False)
        for c in reversed(held):
            self._send(c, False)
        self.x11.XSync(self.dpy, 0)

    def type(self, text: str):
        """Type printable ASCII text and newlines."""
        shift = self._code(self.x11.XStringToKeysym(b"Shift_L"))[0]
        for ch in text:
            code, shifted = self._code(0xFF0D if ch == "\n" else ord(ch))     # Return, or Latin-1 = keysym
            if shifted:
                self._send(shift, True)
            self._send(code, True)
            self._send(code, False)
            if shifted:
                self._send(shift, False)
        self.x11.XSync(self.dpy, 0)
