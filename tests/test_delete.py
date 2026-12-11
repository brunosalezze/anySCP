# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 anySCP contributors
"""Background deletes (DeleteJob): progress per file, symlinks, failures,
cancelling, the trash, and servers that delete a whole tree at once."""

import os
import sys
import time

import pytest
from gi.repository import Gio, GLib

from conftest import AcceptAllPrompter
from anyscp import compat
from anyscp.backends import create_fs
from anyscp.backends.base import Cancelled
from anyscp.backends.local import LocalFileSystem
from anyscp.session import LocalEndpoint
from anyscp.transfer import DeleteJob, AutoDecider


class FSEndpoint:
    is_local = False
    label = "remote"

    def __init__(self, fs):
        self.fs = fs

    def acquire_fs(self):
        return self.fs.clone()

    def release_fs(self, fs, ok=True):
        fs.close()


def make_tree(root):
    """proj/ with 5 files and 3 folders below it: 9 entries with proj itself."""
    os.makedirs(os.path.join(root, "proj", "src", "deep"))
    os.makedirs(os.path.join(root, "proj", "empty"))
    for rel in ("readme.md", "src/main.py", "src/util.py", "src/deep/ünïcode file.txt", "src/deep/z"):
        with open(os.path.join(root, "proj", rel), "w") as f:
            f.write(rel)
    return os.path.join(root, "proj")


def local_info(path):
    return LocalFileSystem().stat_nofollow(compat.to_internal(str(path)))


def folder_link(target, link):
    """A symbolic link to a folder.  Windows lets only administrators (or
    Developer Mode) make one: skip there otherwise."""
    try:
        os.symlink(target, link, target_is_directory=True)
    except OSError as exc:
        if getattr(exc, "winerror", None) == 1314:          # ERROR_PRIVILEGE_NOT_HELD
            pytest.skip("making symbolic links needs administrator rights or Developer Mode")
        raise


def test_local_tree_counts_every_entry(tmp_path):
    proj = make_tree(tmp_path)
    loose = tmp_path / "loose.txt"
    loose.write_text("x")
    job = DeleteJob("Deleting 2 items", LocalEndpoint(), [local_info(proj), local_info(loose)])
    job.execute(AutoDecider())
    assert not os.path.exists(proj) and not loose.exists()
    assert job.total_files == 10                    # 9 in proj + loose.txt
    assert job.done_files == job.deleted == 10
    assert job.fraction == 1.0 and not job.warnings


def test_symlinks_are_removed_not_followed(tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "keep.txt").write_text("keep")
    proj = make_tree(tmp_path / "t")
    folder_link(outside, os.path.join(proj, "link-to-dir"))
    top_link = tmp_path / "top-link"
    folder_link(outside, top_link)
    job = DeleteJob("d", LocalEndpoint(), [local_info(proj), local_info(top_link)])
    job.execute(AutoDecider())
    assert not os.path.lexists(proj) and not os.path.lexists(top_link)
    assert (outside / "keep.txt").read_text() == "keep"


@pytest.mark.skipif(hasattr(os, "geteuid") and os.geteuid() == 0, reason="root ignores permissions")
def test_failures_keep_their_folders_and_the_rest_goes(tmp_path):
    proj = make_tree(tmp_path)
    locked = os.path.join(proj, "src", "deep")
    held = []
    if sys.platform == "win32":                     # Windows does not delete a file that is open
        held = [open(os.path.join(locked, name), "rb") for name in os.listdir(locked)]
    else:
        os.chmod(locked, 0o500)                     # its files cannot be removed
    other = tmp_path / "other.txt"
    other.write_text("x")
    try:
        job = DeleteJob("d", LocalEndpoint(), [local_info(proj), local_info(other)])
        job.execute(AutoDecider())
    finally:
        for fh in held:
            fh.close()
        if not held:
            os.chmod(locked, 0o700)
    assert not other.exists()
    assert not os.path.exists(os.path.join(proj, "readme.md"))
    assert not os.path.exists(os.path.join(proj, "empty"))
    assert sorted(os.listdir(locked)) == ["z", "ünïcode file.txt"]
    assert len(job.warnings) == 2                   # the two files, nothing about their folders
    assert job.done_files == job.total_files        # the bar still reaches the end


def test_paths_from_synchronization(tmp_path):
    proj = make_tree(tmp_path)
    paths = [compat.to_internal(p) for p in (proj, str(tmp_path / "gone-already"))]   # as the sync lists them
    job = DeleteJob("d", LocalEndpoint(), paths)
    job.execute(AutoDecider())
    assert not os.path.exists(proj) and not job.warnings
    assert job.dst_dirs == [compat.to_internal(str(tmp_path))]


def test_cancel_stops_between_files(tmp_path):
    proj = make_tree(tmp_path)
    job = DeleteJob("d", LocalEndpoint(), [local_info(proj)])

    class SlowFS(LocalFileSystem):
        def remove(self, path):
            super().remove(path)
            if job.deleted >= 1:
                job.cancel_event.set()

    class Endpoint(LocalEndpoint):
        def acquire_fs(self):
            return SlowFS()
    job.endpoint = Endpoint()
    with pytest.raises(Cancelled):
        job.execute(AutoDecider())
    assert os.path.isdir(proj) and 0 < job.done_files < job.total_files


def test_trash_and_what_it_cannot_take(tmp_path, monkeypatch):
    a, b = tmp_path / "a.txt", tmp_path / "b"
    a.write_text("a")
    b.mkdir()
    trashed = []

    class FakeFile:
        def __init__(self, path):
            self.path = path

        def trash(self, _cancellable):
            if self.path.endswith("b"):
                raise GLib.Error.new_literal(Gio.io_error_quark(), "no trash here",
                                             Gio.IOErrorEnum.NOT_SUPPORTED)
            trashed.append(self.path)
    monkeypatch.setattr(Gio.File, "new_for_path", FakeFile)
    job = DeleteJob("d", LocalEndpoint(), [local_info(a), local_info(b)], trash=True)
    job.execute(AutoDecider())
    assert trashed == [str(a)]
    assert [i.path for i in job.untrashable] == [compat.to_internal(str(b))] and job.untrashable[0].is_dir
    assert job.total_files == 2 and job.deleted == 1 and not job.warnings


@pytest.fixture(params=["sftp", "scp"])
def remote(request, sshd):
    if request.param == "scp" and sys.platform == "win32":
        pytest.skip("SCP sends POSIX shell commands: the test server, Windows' OpenSSH, runs cmd.exe")
    site = {"protocol": request.param, "host": "127.0.0.1", "port": sshd["port"], "user": sshd["user"],
            "auth": "key", "key_file": sshd["key"]}
    fs = create_fs(site, AcceptAllPrompter())
    fs.connect()
    base = os.path.join(sshd["root"], f"del{time.time_ns()}")
    os.makedirs(base)
    yield fs, base
    fs.close()


def test_remote_delete(remote):
    fs, base = remote
    proj = make_tree(base)
    job = DeleteJob("d", FSEndpoint(fs), [fs.stat_nofollow(proj)])
    job.execute(AutoDecider())
    assert not os.path.exists(proj) and not job.warnings
    if fs.protocol == "scp":
        assert job.total_files == 1                 # rm -rf: one request for the tree
    else:
        assert job.total_files == 9                 # one step per file and folder
    assert job.done_files == job.total_files
