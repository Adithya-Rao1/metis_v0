#!/usr/bin/env python3
"""Build the registry that the preview serves: only the models chosen in docs/MODEL_SHIP_DECISION.md.

    python scripts/build_preview_registry.py \
        --src ~/metis-v1-storage/train --dst ~/metis-v1-storage/registry_preview

`--src` is a registry root that holds every trained and published bundle (manifest.json plus
artifacts/<endpoint>/<version>/); `--dst` receives manifest.json and artifacts/ for the shipped
endpoints only (default LogD, KSOL, MPPB). The source is never changed. Each copied bundle's weights are
re-hashed and compared with the manifest before the result replaces `--dst`; any mismatch, a missing
endpoint or an unpublished one stops the build and leaves `--dst` as it was. The output drops into
admet/registry/ (the registry root the app reads) or is mounted there.

Exit codes: 0 built, 1 refused (reason on stderr), 2 usage error.
"""

from __future__ import annotations

import argparse
import json
import shutil
import sys
from pathlib import Path

SHIPPED = ("logd_oadmet", "ksol_oadmet", "mppb_oadmet")


class BuildRefused(ValueError):
    pass


def build(src: Path, dst: Path, endpoints: tuple[str, ...] = SHIPPED, verify=None) -> list[str]:
    """Copy `endpoints` from registry `src` into a fresh `dst`; returns the endpoints written.
    `verify(bundle_dir) -> hash` recomputes a bundle's weights hash (default: weights_sha256 of members/)."""
    src, dst = Path(src).resolve(), Path(dst).resolve()
    if src == dst or src in dst.parents or dst in src.parents:
        raise BuildRefused("source and destination must be separate folders")
    mp = src / "manifest.json"
    if not mp.is_file():
        raise BuildRefused(f"{mp} not found")
    models = json.loads(mp.read_text()).get("models", {})
    missing = [e for e in endpoints if e not in models]
    if missing:
        raise BuildRefused("not published in the source manifest: " + ", ".join(missing))
    if verify is None:
        from admet.train.bundle import weights_sha256

        def verify(bundle: Path) -> str:
            return weights_sha256(bundle / "members")

    tmp = dst.with_name(dst.name + ".tmp")
    shutil.rmtree(tmp, ignore_errors=True)
    try:
        (tmp / "artifacts").mkdir(parents=True)
        kept = {}
        for ep in endpoints:
            entry = models[ep]
            rel = Path(entry["bundle_dir"])
            if rel.is_absolute() or ".." in rel.parts or rel.parts[:1] != ("artifacts",):
                raise BuildRefused(f"{ep}: bundle_dir {entry['bundle_dir']!r} is not under artifacts/")
            bundle_src = src / rel
            if not bundle_src.is_dir():
                raise BuildRefused(f"{ep}: bundle folder {bundle_src} is missing")
            shutil.copytree(bundle_src, tmp / rel, symlinks=False)
            if verify(tmp / rel) != entry["weights_sha256"]:
                raise BuildRefused(f"{ep}: copied weights do not match the manifest hash")
            kept[ep] = entry
        manifest = {k: v for k, v in json.loads(mp.read_text()).items() if k != "models"}
        manifest["models"] = kept
        (tmp / "manifest.json").write_text(json.dumps(manifest, indent=2))
        old = dst.with_name(dst.name + ".old")
        shutil.rmtree(old, ignore_errors=True)
        if dst.exists():
            dst.rename(old)
        tmp.rename(dst)
        shutil.rmtree(old, ignore_errors=True)
        return list(kept)
    except BaseException:
        shutil.rmtree(tmp, ignore_errors=True)
        raise


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--src", required=True, type=Path)
    ap.add_argument("--dst", required=True, type=Path)
    ap.add_argument(
        "--models", nargs="+", default=list(SHIPPED), help="endpoints to ship (default: the three)"
    )
    a = ap.parse_args(argv)
    try:
        done = build(a.src, a.dst, tuple(a.models))
    except BuildRefused as exc:
        print(f"refused: {exc}", file=sys.stderr)
        return 1
    print("built", a.dst, "with:", ", ".join(done))
    return 0


if __name__ == "__main__":
    sys.exit(main())
