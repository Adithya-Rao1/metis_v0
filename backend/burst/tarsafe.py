"""Pack and unpack a job folder as a tar stream, refusing anything that could write outside the destination.
Both sides unpack data the other side produced, so both use extract_safe: regular files and directories only (no
links, devices or fifos), relative names without `..`, and hard caps on total bytes and member count."""

from __future__ import annotations

import os
import tarfile
from pathlib import Path, PurePosixPath


class UnsafeArchive(ValueError):
    pass


def snapshot(src: Path) -> dict[str, tuple[int, int]]:
    """{relative path: (size, mtime_ns)} of every regular file, to find what a job changed."""
    out = {}
    for p in src.rglob("*"):
        if p.is_file() and not p.is_symlink():
            st = p.stat()
            out[p.relative_to(src).as_posix()] = (st.st_size, st.st_mtime_ns)
    return out


def pack_dir(src: Path, out: Path, only: set[str] | None = None) -> int:
    """Write `src` (contents, not the folder itself) to the uncompressed tar `out`; returns its size in bytes.
    With `only`, regular files are limited to those relative paths (folders are always kept). Symlinks and special
    files are refused rather than followed."""
    with tarfile.open(out, "w", format=tarfile.PAX_FORMAT) as tf:
        for p in sorted(src.rglob("*")):
            if p.is_symlink() or not (p.is_file() or p.is_dir()):
                raise UnsafeArchive("the folder holds a link or special file")
            rel = p.relative_to(src).as_posix()
            if only is not None and p.is_file() and rel not in only:
                continue
            tf.add(p, arcname=rel, recursive=False)
    return out.stat().st_size


def extract_safe(archive: Path, dest: Path, max_bytes: int, max_files: int = 20000) -> int:
    """Extract into the existing folder `dest`; returns bytes written. Raises UnsafeArchive and leaves what was
    extracted so far in place (the caller extracts into a scratch folder and discards it on error)."""
    dest = dest.resolve()
    total = n = 0
    with tarfile.open(archive, "r:") as tf:
        for m in tf:
            n += 1
            if n > max_files:
                raise UnsafeArchive("too many members")
            name = PurePosixPath(m.name)
            if name.is_absolute() or ".." in name.parts or not m.name or "\0" in m.name:
                raise UnsafeArchive("bad member name")
            if not (m.isreg() or m.isdir()):
                raise UnsafeArchive("only regular files and folders are allowed")
            target = (dest / name).resolve()
            if dest != target and dest not in target.parents:
                raise UnsafeArchive("member escapes the destination")
            if m.isdir():
                target.mkdir(parents=True, exist_ok=True)
                continue
            total += m.size
            if total > max_bytes:
                raise UnsafeArchive("archive is too large")
            target.parent.mkdir(parents=True, exist_ok=True)
            if target.is_symlink():
                raise UnsafeArchive("member would replace a link")
            src = tf.extractfile(m)
            if src is None:
                raise UnsafeArchive("unreadable member")
            tmp = target.with_name(target.name + ".part")
            with src, open(tmp, "wb") as f:
                while chunk := src.read(1 << 20):
                    f.write(chunk)
            os.replace(tmp, target)
    _normalise_modes(dest)
    return total


def _normalise_modes(dest: Path) -> None:
    """Whatever the archive or the process umask says, extracted files end up 0644 and folders 0755: nothing is
    group- or world-writable (the QSAR model loader refuses a model file that is), nothing is executable."""
    for p in dest.rglob("*"):
        if p.is_symlink():
            continue
        os.chmod(p, 0o755 if p.is_dir() else 0o644)
