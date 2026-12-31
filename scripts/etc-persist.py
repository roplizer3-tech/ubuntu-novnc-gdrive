#!/usr/bin/env python3
"""Persist /etc across container restarts on the /persist volume.

The container runtime bind-mounts /etc/hosts, /etc/hostname and
/etc/resolv.conf into /etc, so /etc cannot be a plain symlink to /persist the
way the other top-level directories are.  Instead:

  --overlay  first boot: seed /persist/etc from /etc; later boots: apply the
             tombstone list and copy /persist/etc back over /etc.
  --sync     one-shot full mirror of /etc -> /persist/etc (run at boot after
             the entrypoint has finished writing its own files under /etc).
  --daemon   watch /etc with inotify and mirror every change (create, write,
             chmod/chown, rename, delete) to /persist/etc atomically.

Set ETC_SRC / ETC_DST to override the directories (used by the unit tests).
"""

from __future__ import annotations

import ctypes
import ctypes.util
import os
import select
import shutil
import signal
import stat
import struct
import sys

SRC = os.environ.get("ETC_SRC", "/etc")
DST = os.environ.get("ETC_DST", "/persist/etc")
TOMB = ".persist-deleted"
# Files owned by the container runtime: never persisted, never overwritten.
EXCLUDE = {"hosts", "hostname", "resolv.conf", "mtab"}

IN_MODIFY = 0x00000002
IN_ATTRIB = 0x00000004
IN_CLOSE_WRITE = 0x00000008
IN_MOVED_FROM = 0x00000040
IN_MOVED_TO = 0x00000080
IN_CREATE = 0x00000100
IN_DELETE = 0x00000200
IN_DELETE_SELF = 0x00000400
IN_MOVE_SELF = 0x00000800
IN_Q_OVERFLOW = 0x00004000
IN_IGNORED = 0x00008000
IN_ONLYDIR = 0x01000000
IN_EXCL_UNLINK = 0x04000000
IN_NONBLOCK = 0o4000
IN_CLOEXEC = 0o2000000

WATCH_MASK = (
    IN_CREATE | IN_DELETE | IN_MODIFY | IN_CLOSE_WRITE | IN_ATTRIB
    | IN_MOVED_FROM | IN_MOVED_TO | IN_DELETE_SELF | IN_MOVE_SELF
    | IN_ONLYDIR | IN_EXCL_UNLINK
)

_libc = ctypes.CDLL(ctypes.util.find_library("c"), use_errno=True)
_libc.inotify_init1.argtypes = [ctypes.c_int]
_libc.inotify_init1.restype = ctypes.c_int
_libc.inotify_add_watch.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_uint32]
_libc.inotify_add_watch.restype = ctypes.c_int
_libc.inotify_rm_watch.argtypes = [ctypes.c_int, ctypes.c_int]
_libc.inotify_rm_watch.restype = ctypes.c_int


# ---------------------------------------------------------------------------
# filesystem helpers (mirror entries while preserving symlinks and metadata)
# ---------------------------------------------------------------------------

def _lstat(path: str):
    try:
        return os.lstat(path)
    except OSError:
        return None


def _remove(path: str) -> None:
    st = _lstat(path)
    if st is None:
        return
    if stat.S_ISDIR(st.st_mode):
        shutil.rmtree(path, ignore_errors=True)
    else:
        try:
            os.unlink(path)
        except OSError:
            pass


def _ensure_parent(path: str) -> None:
    parent = os.path.dirname(path)
    if parent and not os.path.isdir(parent):
        os.makedirs(parent, exist_ok=True)


def _apply_meta(path: str, st: os.stat_result) -> None:
    try:
        os.chown(path, st.st_uid, st.st_gid, follow_symlinks=False)
    except OSError:
        pass
    if not stat.S_ISLNK(st.st_mode):
        try:
            os.chmod(path, stat.S_IMODE(st.st_mode))
        except OSError:
            pass
    try:
        os.utime(path, (st.st_atime, st.st_mtime), follow_symlinks=False)
    except (OSError, NotImplementedError):
        pass


def copy_entry(src: str, dst: str) -> None:
    """Mirror one entry (regular file, symlink or directory) from src to dst."""
    st = _lstat(src)
    if st is None:
        return
    if stat.S_ISLNK(st.st_mode):
        target = os.readlink(src)
        _ensure_parent(dst)
        if os.path.isdir(dst) and not os.path.islink(dst):
            shutil.rmtree(dst, ignore_errors=True)
        tmp = f"{dst}.etcp.{os.getpid()}"
        try:
            os.unlink(tmp)
        except OSError:
            pass
        os.symlink(target, tmp)
        os.replace(tmp, dst)
        try:
            os.lchown(dst, st.st_uid, st.st_gid)
        except OSError:
            pass
    elif stat.S_ISDIR(st.st_mode):
        if os.path.islink(dst) or (os.path.exists(dst) and not os.path.isdir(dst)):
            _remove(dst)
        os.makedirs(dst, exist_ok=True)
        _apply_meta(dst, st)
    elif stat.S_ISREG(st.st_mode):
        _ensure_parent(dst)
        if os.path.isdir(dst) and not os.path.islink(dst):
            shutil.rmtree(dst, ignore_errors=True)
        tmp = f"{dst}.etcp.{os.getpid()}"
        with open(src, "rb") as fsrc, open(tmp, "wb") as fdst:
            shutil.copyfileobj(fsrc, fdst, 256 * 1024)
        _apply_meta(tmp, st)
        os.replace(tmp, dst)


def mirror_tree(src: str, dst: str, skip: frozenset = frozenset()) -> None:
    st = _lstat(src)
    if st is None:
        return
    if stat.S_ISDIR(st.st_mode) and not stat.S_ISLNK(st.st_mode):
        copy_entry(src, dst)
        try:
            names = os.listdir(src)
        except OSError:
            return
        for name in names:
            if name in skip:
                continue
            mirror_tree(os.path.join(src, name), os.path.join(dst, name))
    else:
        copy_entry(src, dst)


def prune_tree(src: str, dst: str) -> None:
    """Remove entries in dst that no longer exist in src (recursively)."""
    st_src = _lstat(src)
    st_dst = _lstat(dst)
    if st_dst is None:
        return
    if st_src is None:
        _remove(dst)
        return
    if (stat.S_ISDIR(st_src.st_mode) and not stat.S_ISLNK(st_src.st_mode)
            and stat.S_ISDIR(st_dst.st_mode) and not stat.S_ISLNK(st_dst.st_mode)):
        for name in os.listdir(dst):
            prune_tree(os.path.join(src, name), os.path.join(dst, name))


# ---------------------------------------------------------------------------
# tombstones (deletions that must not come back from the image on next boot)
# ---------------------------------------------------------------------------

def _tomb_path() -> str:
    return os.path.join(DST, TOMB)


def load_tombstones() -> set[str]:
    try:
        with open(_tomb_path(), "r", encoding="utf-8", errors="replace") as fh:
            return {line.strip() for line in fh if line.strip()}
    except OSError:
        return set()


def save_tombstones(items: set[str]) -> None:
    try:
        os.makedirs(DST, exist_ok=True)
        tmp = _tomb_path() + f".tmp.{os.getpid()}"
        with open(tmp, "w", encoding="utf-8") as fh:
            for rel in sorted(items):
                fh.write(rel + "\n")
        os.replace(tmp, _tomb_path())
    except OSError:
        pass


# ---------------------------------------------------------------------------
# modes
# ---------------------------------------------------------------------------

def overlay() -> int:
    """Restore persisted /etc on boot (seed /persist/etc on first boot)."""
    os.makedirs(DST, exist_ok=True)
    try:
        dst_entries = os.listdir(DST)
    except OSError:
        dst_entries = []
    if not dst_entries:
        # First boot: seed the volume from the image's /etc.
        for name in os.listdir(SRC):
            if name in EXCLUDE:
                continue
            mirror_tree(os.path.join(SRC, name), os.path.join(DST, name))
        return 0

    # Deletions recorded while running must stay deleted.
    for rel in load_tombstones():
        if not os.path.lexists(os.path.join(DST, rel)):
            _remove(os.path.join(SRC, rel))

    # Persisted values win over image defaults.
    for name in dst_entries:
        if name in EXCLUDE or name == TOMB:
            continue
        mirror_tree(os.path.join(DST, name), os.path.join(SRC, name))
    return 0


def sync() -> int:
    """One-shot exact mirror of /etc -> /persist/etc."""
    os.makedirs(DST, exist_ok=True)
    src_names = set(os.listdir(SRC))
    for name in src_names:
        if name in EXCLUDE:
            continue
        mirror_tree(os.path.join(SRC, name), os.path.join(DST, name))
    for name in os.listdir(DST):
        if name in EXCLUDE or name == TOMB:
            continue
        if name not in src_names:
            _remove(os.path.join(DST, name))
        else:
            prune_tree(os.path.join(SRC, name), os.path.join(DST, name))
    return 0


class Watcher:
    def __init__(self) -> None:
        self.fd = -1
        self.wds: dict[int, str] = {}
        self.paths: dict[str, int] = {}
        self.tombs = load_tombstones()
        self.stopping = False

    # -- watch management ---------------------------------------------------
    def add_watch(self, path: str) -> None:
        wd = _libc.inotify_add_watch(self.fd, os.fsencode(path), WATCH_MASK)
        if wd < 0:
            return
        self.wds[wd] = path
        self.paths[path] = wd

    def watch_tree(self, root: str) -> None:
        for dirpath, dirnames, _filenames in os.walk(root, followlinks=False):
            dirnames[:] = [
                d for d in dirnames
                if not os.path.islink(os.path.join(dirpath, d))
            ]
            self.add_watch(dirpath)

    def drop_tree(self, root: str) -> None:
        root = os.path.normpath(root)
        prefix = root + os.sep
        for wd, p in list(self.wds.items()):
            if p == root or p.startswith(prefix):
                try:
                    _libc.inotify_rm_watch(self.fd, wd)
                except OSError:
                    pass
                self.wds.pop(wd, None)
                self.paths.pop(p, None)

    # -- tombstones ---------------------------------------------------------
    def add_tomb(self, rel: str) -> None:
        if rel in EXCLUDE:
            return
        if rel not in self.tombs:
            self.tombs.add(rel)
            save_tombstones(self.tombs)

    def clear_tomb(self, rel: str) -> None:
        if rel in self.tombs:
            self.tombs.discard(rel)
            save_tombstones(self.tombs)

    # -- event handling -----------------------------------------------------
    def _dispatch(self, wd: int, mask: int, name: str) -> None:
        if mask & IN_Q_OVERFLOW:
            sync()
            self.watch_tree(SRC)
            return
        if mask & IN_IGNORED:
            path = self.wds.pop(wd, None)
            if path:
                self.paths.pop(path, None)
            return
        if not name:
            return
        base = self.wds.get(wd)
        if base is None:
            return
        if base == SRC and name in EXCLUDE:
            return
        src = os.path.join(base, name)
        rel = os.path.relpath(src, SRC)
        if rel == "." or rel.startswith(".."):
            return
        dst = os.path.join(DST, rel)
        try:
            if mask & (IN_CREATE | IN_MOVED_TO):
                st = _lstat(src)
                if st is not None and stat.S_ISDIR(st.st_mode) and not stat.S_ISLNK(st.st_mode):
                    mirror_tree(src, dst)
                    self.watch_tree(src)
                else:
                    copy_entry(src, dst)
                self.clear_tomb(rel)
            elif mask & (IN_DELETE | IN_MOVED_FROM):
                _remove(dst)
                self.drop_tree(src)
                self.add_tomb(rel)
            elif mask & (IN_MODIFY | IN_CLOSE_WRITE):
                st = _lstat(src)
                if st is not None and stat.S_ISREG(st.st_mode):
                    copy_entry(src, dst)
            elif mask & IN_ATTRIB:
                st = _lstat(src)
                if st is not None:
                    if not os.path.lexists(dst):
                        copy_entry(src, dst)
                    else:
                        _apply_meta(dst, st)
        except OSError:
            pass

    def _handle(self, buf: bytes) -> None:
        i = 0
        n = len(buf)
        while i + 16 <= n:
            wd, mask, _cookie, ln = struct.unpack_from("iIII", buf, i)
            i += 16
            raw = buf[i:i + ln]
            i += ln
            name = raw.split(b"\0", 1)[0].decode("utf-8", "replace")
            self._dispatch(wd, mask, name)

    def run(self) -> int:
        os.makedirs(DST, exist_ok=True)
        self.fd = _libc.inotify_init1(IN_NONBLOCK | IN_CLOEXEC)
        if self.fd < 0:
            err = ctypes.get_errno()
            print(f"[etc-persist] inotify_init1 failed: {os.strerror(err)}", file=sys.stderr)
            return 1

        def _stop(_signum, _frame):  # noqa: ANN001, ARG001
            self.stopping = True

        signal.signal(signal.SIGTERM, _stop)
        signal.signal(signal.SIGINT, _stop)

        self.watch_tree(SRC)
        print(f"[etc-persist] watching {SRC} -> {DST} ({len(self.wds)} directories)", flush=True)
        while not self.stopping:
            try:
                ready, _, _ = select.select([self.fd], [], [], 1.0)
            except InterruptedError:
                continue
            if not ready:
                continue
            try:
                buf = os.read(self.fd, 64 * 1024)
            except BlockingIOError:
                continue
            except OSError:
                break
            if not buf:
                break
            self._handle(buf)
        try:
            os.close(self.fd)
        except OSError:
            pass
        return 0


def main(argv: list[str]) -> int:
    mode = argv[1] if len(argv) > 1 else "--daemon"
    if mode == "--overlay":
        return overlay()
    if mode == "--sync":
        return sync()
    if mode == "--daemon":
        return Watcher().run()
    print(f"usage: {argv[0]} [--overlay|--sync|--daemon]", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv))
