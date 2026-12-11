# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 anySCP contributors
"""Stands in for the default app of *.anyscptest files in open_scenario.py.

    fake_default_app.py <reports dir> <file>

Writes what it was given to a report (the path, whether the file is there and
its content, its own environment), then edits and saves the file the way a
user of an editor would.  Run with -I: a PYTHONHOME or PYTHONPATH that leaked
from anySCP must not stop it from reporting that it leaked."""

import json
import os
import sys
import time


def main():
    reports, path = sys.argv[1], sys.argv[-1]
    report = {"argv": sys.argv[2:], "cwd": os.getcwd(), "pid": os.getpid(),
              "exists": os.path.isfile(path), "env": dict(os.environ)}
    try:
        with open(path, "rb") as fh:
            report["content"] = fh.read().decode("utf-8", "replace")
        time.sleep(0.3)                     # opened, read; the user types, then saves
        with open(path, "ab") as fh:
            fh.write(b"edited by the default app\n")
        report["saved"] = True
    except OSError as exc:
        report["error"] = repr(exc)
    os.makedirs(reports, exist_ok=True)
    tmp = os.path.join(reports, f".{os.getpid()}.tmp")
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(report, fh)
    os.replace(tmp, os.path.join(reports, f"{time.time():.6f}-{os.getpid()}.json"))


main()
