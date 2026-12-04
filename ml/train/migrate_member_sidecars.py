"""One-off repair for chemprop bundles trained before the sidecar fix (member_XX.json was overwritten by the
ensemble's seed/subset record, so kind/params/y_mean/y_std were lost). The values are deterministic: kind and
params come from meta.json; y_mean/y_std are the mean/std of the member's scaffold-resampled training subset,
re-derived from train_data.json and checked against the recorded subset hash. The model weights (.ckpt) are
untouched. After writing member_XX.chemprop.json it updates meta.json weights_sha256 (members/ hash).
Usage: python -m ml.train.migrate_member_sidecars <bundle_dir>"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import numpy as np

from ml.train.bundle import weights_sha256
from ml.train.chemprop_member import meta_path
from ml.train.ensemble import _hash_ints, member_subset, scaffold_groups


def migrate(bundle: Path | str) -> int:
    bundle = Path(bundle)
    meta = json.loads((bundle / "meta.json").read_text())
    td = json.loads((bundle / "train_data.json").read_text())
    smiles, y = td["smiles"], np.asarray(td["y"], float)
    groups = scaffold_groups(smiles)
    n = 0
    for k in range(meta["n_members"]):
        ckpt = bundle / "members" / f"member_{k:02d}.ckpt"
        side = json.loads(ckpt.with_suffix(".json").read_text())
        idx = member_subset(groups, side["seed"], 0.8)
        if _hash_ints(idx) != side["subset_sha"] or len(idx) != side["n_train"]:
            raise SystemExit(f"member {k}: re-derived subset does not match the recorded hash")
        ys = y[idx]
        meta_path(ckpt).write_text(
            json.dumps(
                {
                    "kind": meta["kind"],
                    "params": meta["member_params"],
                    "y_mean": float(ys.mean()) if meta["kind"] == "regression" else 0.0,
                    "y_std": (float(ys.std() or 1.0)) if meta["kind"] == "regression" else 1.0,
                }
            )
        )
        n += 1
    meta["weights_sha256_before_sidecar_repair"] = meta["weights_sha256"]
    meta["weights_sha256"] = weights_sha256(bundle / "members")
    (bundle / "meta.json").write_text(json.dumps(meta))
    return n


if __name__ == "__main__":
    print(f"repaired {migrate(sys.argv[1])} members")
