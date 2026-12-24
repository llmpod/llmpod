"""Cache pristine root filesystems only on filesystems with FICLONE."""

from contextlib import contextmanager
import errno
import fcntl
import hashlib
import os
from pathlib import Path
import re
import shutil
import tempfile
import subprocess

UNSUPPORTED = (errno.EOPNOTSUPP, errno.ENOTTY, errno.EXDEV, errno.EINVAL, errno.ENOSYS)


def clone(src, dst):
    with open(src, "rb") as source, open(dst, "xb") as dest:
        fcntl.ioctl(dest.fileno(), 0x40049409, source.fileno())  # FICLONE
    shutil.copystat(src, dst)


def supported(base):
    with tempfile.TemporaryDirectory(dir=base) as tmp:
        file = Path(tmp) / "original"
        file.write_bytes(b"probe")
        try:
            clone(file, Path(tmp) / "copy")
        except OSError as exc:
            if exc.errno in UNSUPPORTED:
                return False
            raise
    return True


@contextmanager
def locked(base, key):
    base.mkdir(exist_ok=True)
    with (base / ("." + key + ".lock")).open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        yield


def unpack(layers, root, extract):
    root = Path(root)
    if not os.getenv("UDOCKER_DIR"):
        return extract(layers, str(root))
    base = Path(os.environ["UDOCKER_DIR"]) / "base"
    base.mkdir(exist_ok=True)
    if not supported(base):
        return extract(layers, str(root))
    # Earlier caches could retain files removed by upper layers.
    digest = hashlib.sha256(b"llmpod-rootfs-v2\0")
    for path in layers:
        with open(path, "rb") as stream:
            sha = hashlib.file_digest(stream, "sha256")
        if Path(path).name.startswith("sha256:") and Path(path).name != "sha256:" + sha.hexdigest():
            raise ValueError("invalid layer digest")
        digest.update(sha.digest())
    key = digest.hexdigest()
    cache = base / key
    with locked(base, key):
        if not cache.is_dir():
            # LocalRepository registers the container tree for whiteout
            # removal. Extract in the new container's own empty ROOT, then
            # publish that tree atomically. A separate mount needs no copy.
            if not extract(layers, str(root)):
                return False
            try:
                root.rename(cache)
            except OSError as exc:
                if exc.errno == errno.EXDEV:
                    return True
                raise
        referenced = False
        try:
            root.mkdir(exist_ok=True)
            # Never share writable inodes. Preserve symlinks and fail on ENOSPC.
            result = subprocess.run(
                ["cp", "-a", "--reflink=always", str(cache) + "/.", root],
                env=dict(os.environ, LC_ALL="C"),
                capture_output=True,
                text=True,
            )
            if not result.returncode:
                (root.parent / ".llmpod-base").write_text(key)
                referenced = True
                return True
            if not any(
                msg in result.stderr
                for msg in ("Operation not supported", "Invalid cross-device link", "Invalid argument")
            ):
                raise OSError(result.stderr[-500:])
        finally:
            if not referenced:
                _release_locked(base.parent, key)
    # A partial copy must not survive fallback. Free unreferenced cache
    # space and release the digest lock before the second extraction.
    shutil.rmtree(root)
    root.mkdir()
    return extract(layers, str(root))


def release(key):
    if not re.fullmatch("[0-9a-f]{64}", key) or not os.getenv("UDOCKER_DIR"):
        return
    repo = Path(os.environ["UDOCKER_DIR"])
    base = repo / "base"
    with locked(base, key):
        _release_locked(repo, key)


def _release_locked(repo, key):
    base = repo / "base"
    # A completed create moves from staging into containers in that order.
    for parent in (repo / ".llmpod/tmp", repo / "containers"):
        if not parent.is_dir():
            continue
        for directory in parent.iterdir():
            if directory.is_symlink() or not directory.is_dir():
                continue
            if parent.name == "tmp" and directory.name.startswith("create-"):
                if any(marker.read_text() == key for marker in directory.glob("*/.llmpod-base")):
                    return
                continue
            marker = directory / ".llmpod-base"
            if marker.exists() and marker.read_text() == key:
                return
    if (base / key).is_dir():
        shutil.rmtree(base / key)
