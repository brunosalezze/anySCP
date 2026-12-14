# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 anySCP contributors
"""Opening a file with its default app on Windows: cmd.exe must not parse the
file's name (tests/gui/open_scenario.py opens such files for real)."""

import subprocess
import sys

import pytest

from anyscp import compat

NAMES = ["plain.txt", "with space.txt", "R&D.pdf", "a^b.txt", "50%OFF%.txt", "semi;comma,eq=.txt",
         "(1) !x.txt", "über.txt"]


@pytest.mark.parametrize("name", NAMES)
def test_windows_path_is_not_parsed_by_cmd(monkeypatch, name):
    calls = []
    monkeypatch.setattr(compat, "IS_WINDOWS", True)
    monkeypatch.setattr(compat, "host_env", lambda: {"PATH": r"C:\Windows\system32"})
    monkeypatch.setattr(compat, "safe_cwd", lambda: r"C:\Windows")
    monkeypatch.setattr(subprocess, "Popen", lambda args, **kw: calls.append((args, kw)))
    path = "C:\\Users\\me\\AppData\\Local\\Temp\\anySCP-edit\\0123456789ab\\" + name
    assert compat.open_path(path)
    (args, kw), = calls
    assert args == compat.OPEN_COMMAND          # a string: no list2cmdline quoting
    assert name not in args
    assert kw["env"]["ANYSCP_OPEN_PATH"] == path
    assert kw["env"]["PATH"] == r"C:\Windows\system32"      # the host environment, as before


@pytest.mark.skipif(sys.platform != "win32", reason="runs cmd.exe")
@pytest.mark.parametrize("name", NAMES)
def test_cmd_expands_the_path_once(tmp_path, name):
    # The command, with "echo" for "start" (nothing is opened); /u: UTF-16 output.
    command = compat.OPEN_COMMAND.replace('start ""', "echo").replace("cmd ", "cmd /u ", 1)
    path = str(tmp_path / name)
    env = dict(compat.os.environ, ANYSCP_OPEN_PATH=path, OFF="WRONG")
    out = subprocess.run(command, env=env, capture_output=True, timeout=30, check=True).stdout
    assert out.decode("utf-16-le").strip() == f'"{path}"'


# Copies of server files opened with their default app go to the temporary
# folder: the Microsoft Store package hides new folders under %LOCALAPPDATA%
# from other programs.

@pytest.mark.skipif(sys.platform == "win32", reason="POSIX permissions")
def test_private_temp_dir_is_private_and_per_user(monkeypatch, tmp_path):
    import os
    import tempfile
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    path = compat.private_temp_dir("anySCP-edit")
    assert path == os.path.join(os.path.realpath(tmp_path), f"anySCP-edit-{os.getuid()}")
    assert os.stat(path).st_mode & 0o777 == 0o700
    assert compat.private_temp_dir("anySCP-edit") == path        # again: the same folder


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX permissions")
@pytest.mark.parametrize("plant", ["symlink", "open_folder", "file"])
def test_private_temp_dir_refuses_what_is_not_ours(monkeypatch, tmp_path, plant):
    import os
    import tempfile
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    target = tmp_path / f"anySCP-edit-{os.getuid()}"
    if plant == "symlink":
        (tmp_path / "elsewhere").mkdir(mode=0o700)
        target.symlink_to(tmp_path / "elsewhere")
    elif plant == "open_folder":
        target.mkdir()
        target.chmod(0o777)
    else:
        target.write_text("x")
    with pytest.raises(OSError):
        compat.private_temp_dir("anySCP-edit")


@pytest.mark.skipif(sys.platform != "win32", reason="Windows %TEMP%")
def test_private_temp_dir_on_windows_is_in_temp(monkeypatch, tmp_path):
    import os
    import tempfile
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    path = compat.private_temp_dir("anySCP-edit")
    assert path == os.path.join(os.path.realpath(tmp_path), "anySCP-edit")
    assert os.path.isdir(path)
