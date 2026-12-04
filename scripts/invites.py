#!/usr/bin/env python3
"""Manage the invite allowlist file (the format of METIS_INVITE_ALLOWLIST_FILE).

    python scripts/invites.py --file invites.txt list [--inline]
    python scripts/invites.py --file invites.txt add alice@example.org bob@example.org
    python scripts/invites.py --file invites.txt remove alice@example.org
    python scripts/invites.py --file invites.txt check alice@example.org
    python scripts/invites.py --file invites.txt validate [--strict]

`--file` defaults to the METIS_INVITE_ALLOWLIST_FILE environment variable. Parsing and normalisation come
from `backend.accounts.config` (the code the app runs), not a copy. The tool reads and writes that one local
file; it opens no network connection and sends nothing. Writes are atomic (temp file in the same folder, then
rename), keep comments, blank lines and a BOM, and change nothing at all if any argument is refused.

Exit codes: 0 success, 1 refused or problems found (`check`: not admitted), 2 usage error.

Only the inline value METIS_INVITE_ALLOWLIST is outside this tool: the app merges it with the file, `check`
looks at the file alone. See docs/runbooks/LAUNCH_CHECKLIST.md for how a change reaches the running app.
"""

from __future__ import annotations

import argparse
import contextlib
import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from backend.accounts import config as cfgmod  # noqa: E402

BOM = b"\xef\xbb\xbf"


class Refused(Exception):
    """A request this tool will not carry out; the message never contains an address."""


# ---------------------------------------------------------------------------------------------- reading
def _read(path: Path) -> tuple[bytes, str]:
    """(BOM prefix, text). Refuses what the app itself would ignore: unreadable, over 1 MB, not UTF-8."""
    try:
        data = path.read_bytes()
    except OSError as exc:
        raise Refused(f"cannot read the file ({type(exc).__name__})") from None
    if len(data) > cfgmod.INVITE_FILE_MAX_BYTES:
        raise Refused(
            f"the file is larger than {cfgmod.INVITE_FILE_MAX_BYTES} bytes; the app ignores all of it"
        )
    bom = BOM if data.startswith(BOM) else b""
    try:
        return bom, data[len(bom) :].decode("utf-8")
    except UnicodeDecodeError:
        raise Refused("the file is not valid UTF-8; the app ignores all of it") from None


def _split_line(line: str) -> tuple[str, list[str], str]:
    """(code part, raw tokens, comment part) of one line, split the way config._parse_invites does."""
    m = cfgmod._COMMENT.search(line)
    code, comment = (line[: m.start()], line[m.start() :]) if m else (line, "")
    return code, [t for t in cfgmod._SPLIT.split(code) if t], comment


def _kept(token: str) -> bool:
    """True when the app keeps this normalised token (the filter at the end of config._parse_invites)."""
    return "@" in token and not token.startswith("@") and "*" not in token


def _signup_problem(norm: str) -> str | None:
    """Why the sign-up form would refuse this address outright (422) even though it is listed, else None."""
    from backend.accounts.router import _norm_email  # lazy: pulls in the API stack

    try:
        _norm_email(norm)
    except ValueError:
        return "sign-up rejects this form of address as invalid"
    return None


def entries(path: Path) -> frozenset[str]:
    """What the app would parse out of this file alone."""
    _, text = _read(path)
    return cfgmod._parse_invites(text)


def _config_for(path: Path) -> cfgmod.AccountsConfig:
    return cfgmod.AccountsConfig(
        signup_mode="allowlist", invite_allowlist="", invite_allowlist_file=str(path)
    )


# ---------------------------------------------------------------------------------------------- writing
def _atomic_write(path: Path, payload: bytes) -> None:
    if len(payload) > cfgmod.INVITE_FILE_MAX_BYTES:
        raise Refused("the result would be larger than 1 MB, which the app ignores; nothing was written")
    mode = path.stat().st_mode & 0o7777 if path.exists() else 0o600
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(payload)
            fh.flush()
            os.fsync(fh.fileno())
        os.chmod(tmp, mode)
        os.replace(tmp, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp)
        raise


def _normalise_new(raw: list[str]) -> list[str]:
    out: list[str] = []
    for item in raw:
        norm = cfgmod._norm_invite(item)
        if not norm or cfgmod._parse_invites(norm) != frozenset({norm}):
            # wildcards, bare domains, text without '@', and anything that would split or be a comment
            raise Refused(
                "an argument is not a single exact email address (no wildcards, domains, spaces or '#')"
            )
        problem = _signup_problem(norm)
        if problem:
            raise Refused(f"an argument is refused: {problem}")
        if norm in out:
            raise Refused("an address was given twice")
        out.append(norm)
    return out


def add(path: Path, raw: list[str]) -> int:
    new = _normalise_new(raw)
    if path.exists():
        bom, text = _read(path)
    else:
        bom, text = b"", ""
    present = cfgmod._parse_invites(text)
    if any(n in present for n in new):
        raise Refused("an address is already on the list; nothing was changed")
    if text and not text.endswith(("\n", "\r")):
        text += "\n"
    text += "".join(n + "\n" for n in new)
    _atomic_write(path, bom + text.encode("utf-8"))
    print(f"added {len(new)}; the list now has {len(cfgmod._parse_invites(text))} entries")
    return 0


def remove(path: Path, raw: list[str]) -> int:
    targets = [cfgmod._norm_invite(r) for r in raw]
    if len(set(targets)) != len(targets):
        raise Refused("an address was given twice")
    bom, text = _read(path)
    present = cfgmod._parse_invites(text)
    if any(t not in present for t in targets):
        raise Refused("an address is not on the list; nothing was changed")
    gone = set(targets)
    out: list[str] = []
    for line in text.splitlines(keepends=True):
        code, toks, comment = _split_line(line)
        hit = [t for t in toks if cfgmod._norm_invite(t) in gone]
        if not hit:
            out.append(line)
            continue
        rest = [t for t in toks if cfgmod._norm_invite(t) not in gone]
        if not rest:
            continue  # the line (and its trailing comment) existed for this invitee: drop it whole
        eol = line[len(line.rstrip("\r\n\x0b\x0c\x1c\x1d\x1e\x85  ")) :]
        out.append(", ".join(rest) + comment.rstrip("\r\n") + eol)
    new_text = "".join(out)
    _atomic_write(path, bom + new_text.encode("utf-8"))
    print(f"removed {len(targets)}; the list now has {len(cfgmod._parse_invites(new_text))} entries")
    return 0


# ---------------------------------------------------------------------------------------------- reporting
def list_cmd(path: Path, inline: bool) -> int:
    found = sorted(entries(path))
    print(",".join(found) if inline else "\n".join(found))
    return 0


def check(path: Path, email: str) -> int:
    """Ask the app's own functions: sign-up first normalises and validates the address (router._norm_email),
    then calls signup_allowed; both are applied here."""
    try:
        from backend.accounts.router import _norm_email

        norm = _norm_email(email)
    except ValueError:
        print(
            "NOT ADMITTED: sign-up rejects this as an invalid address (422) before the allowlist is consulted"
        )
        return 1
    if cfgmod.signup_allowed(_config_for(path), norm):
        print("ADMITTED: the address is on the allowlist file")
        return 0
    print(
        "NOT ADMITTED: the address is not on the allowlist file (the app still answers 202 and sends no mail)"
    )
    return 1


def validate(path: Path, strict: bool) -> int:
    errors: list[str] = []
    warnings: list[str] = []
    try:
        data = path.read_bytes()
    except OSError as exc:
        print(f"ERROR cannot read the file ({type(exc).__name__}); the app would add nothing from it")
        return 1
    if len(data) > cfgmod.INVITE_FILE_MAX_BYTES:
        errors.append(
            f"size {len(data)} bytes exceeds {cfgmod.INVITE_FILE_MAX_BYTES}: the app ignores the whole file"
        )
    if data.startswith(BOM):
        warnings.append(
            "file starts with a UTF-8 BOM (the app accepts it; remove it if other tools read this file)"
        )
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        errors.append("not valid UTF-8: the app ignores the whole file")
        text = ""
    seen: dict[str, int] = {}
    comment_lines = trailing = blank = entries_n = 0
    for no, line in enumerate(text.splitlines(), 1):
        code, toks, comment = _split_line(line)
        if not line.strip():
            blank += 1
        elif comment and not code.strip():
            comment_lines += 1
        elif comment:
            trailing += 1
        for tok in toks:
            norm = cfgmod._norm_invite(tok)
            if not _kept(norm):
                errors.append(
                    f"line {no}: malformed entry (needs one '@', no leading '@', no '*'): the app ignores it"
                )
                continue
            problem = _signup_problem(norm)
            if problem:
                errors.append(f"line {no}: {problem}")
            if norm in seen:
                warnings.append(f"line {no}: duplicate of line {seen[norm]}")
            else:
                seen[norm] = no
                entries_n += 1
    print(
        f"{entries_n} distinct entries, {comment_lines} comment lines, "
        f"{trailing} lines with a trailing comment, "
        f"{blank} blank lines, {len(data)} bytes"
    )
    for msg in errors:
        print("ERROR", msg)
    for msg in warnings:
        print("WARNING", msg)
    if not errors and not warnings:
        print("OK")
    return 1 if errors or (strict and warnings) else 0


# ---------------------------------------------------------------------------------------------- CLI
def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="invites.py", description=__doc__.split("\n\n")[0])
    p.add_argument("--file", default=os.environ.get("METIS_INVITE_ALLOWLIST_FILE", ""), help="allowlist file")
    sub = p.add_subparsers(dest="cmd", required=True)
    ls = sub.add_parser("list", help="print the normalised entries the app would load from the file")
    ls.add_argument(
        "--inline", action="store_true", help="one comma-separated line (for METIS_INVITE_ALLOWLIST)"
    )
    sub.add_parser("add", help="append addresses").add_argument("emails", nargs="+")
    sub.add_parser("remove", help="remove addresses").add_argument("emails", nargs="+")
    sub.add_parser("check", help="would sign-up admit this address?").add_argument("email")
    va = sub.add_parser("validate", help="report problems in the file (addresses are never printed)")
    va.add_argument("--strict", action="store_true", help="warnings also give exit code 1")
    args = p.parse_args(argv)
    if not args.file:
        p.error("give --file or set METIS_INVITE_ALLOWLIST_FILE")
    path = Path(args.file)
    try:
        if args.cmd == "list":
            return list_cmd(path, args.inline)
        if args.cmd == "add":
            return add(path, args.emails)
        if args.cmd == "remove":
            return remove(path, args.emails)
        if args.cmd == "check":
            return check(path, args.email)
        return validate(path, args.strict)
    except Refused as exc:
        print(f"refused: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
