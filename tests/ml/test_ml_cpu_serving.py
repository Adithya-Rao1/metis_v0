"""CPU serving of chemprop bundles: sidecar merge, legacy-sidecar target-scaling recovery, map_location=cpu.
Everything except the last test runs without torch/chemprop."""

import json
from pathlib import Path

import numpy as np
import pytest
from ml_synth import make_molecules, regression_labels

from ml.train import bundle as B
from ml.train.ensemble import EnsemblePool, _hash_ints, member_seed, member_subset, scaffold_groups
from ml.train.member import MemberModel


class ScalingMember(MemberModel):
    """Writes its own sidecar (like ChempropMember.save) so the pool's side data must be merged, not clobbered."""

    backend = "fake"

    def fit(self, smiles, y, seed):
        self.y_mean, self.y_std = float(np.mean(y)), float(np.std(y) or 1.0)
        return self

    def predict(self, smiles):
        return np.zeros(len(smiles))

    def save(self, path):
        Path(path).write_bytes(b"x")
        Path(path).with_suffix(".json").write_text(
            json.dumps({"kind": self.kind, "params": self.params, "y_mean": self.y_mean, "y_std": self.y_std})
        )

    @classmethod
    def load(cls, path, kind=None, params=None):
        side = json.loads(Path(path).with_suffix(".json").read_text())
        m = cls(side.get("kind", kind), **(side.get("params") or params or {}))
        m.y_mean, m.y_std = side.get("y_mean"), side.get("y_std")
        return m


def test_pool_sidecar_merges_member_save_data_and_resume_still_matches(tmp_path):
    smiles = make_molecules(60, 3)
    y = regression_labels(smiles)
    pool = EnsemblePool(ScalingMember, "regression", {}, 2, 0).train(smiles, y, tmp_path)
    side = json.loads((tmp_path / "member_00.json").read_text())
    assert {"kind", "params", "y_mean", "y_std", "member", "seed", "subset_sha", "n_train"} <= set(side)
    reused = []
    pool2 = EnsemblePool(ScalingMember, "regression", {}, 2, 0).train(
        smiles, y, tmp_path, on_member=lambda k, r: reused.append(r)
    )
    assert reused == [True, True]
    assert pool2.members[0].y_mean == pytest.approx(pool.members[0].y_mean)


def test_restore_target_scaling_from_legacy_sidecar(tmp_path):
    smiles = make_molecules(60, 3)
    y = np.asarray(regression_labels(smiles))
    groups = scaffold_groups(smiles)
    members = []
    md = tmp_path / "members"
    md.mkdir()
    pool = EnsemblePool(ScalingMember, "regression", {}, 2, 0)
    for k in range(2):
        idx = member_subset(groups, member_seed(0, k))
        side = {"member": k, "seed": member_seed(0, k), "subset_sha": _hash_ints(idx), "n_train": len(idx)}
        (md / f"member_{k:02d}.json").write_text(
            json.dumps(side)
        )  # legacy: nothing but the pool's own fields
        (md / f"member_{k:02d}.ckpt").write_bytes(b"x")
        members.append(ScalingMember.load(md / f"member_{k:02d}.ckpt", "regression", {}))
    assert members[0].y_mean is None
    pool.members = members
    meta = {"kind": "regression", "base_seed": 0}
    B._restore_target_scaling(pool, md, smiles, y.tolist(), meta)
    idx0 = member_subset(groups, member_seed(0, 0))
    assert members[0].y_mean == pytest.approx(y[idx0].mean())
    assert members[0].y_std == pytest.approx(y[idx0].std())


def test_restore_target_scaling_refuses_a_mismatched_subset(tmp_path):
    smiles = make_molecules(60, 3)
    md = tmp_path / "members"
    md.mkdir()
    (md / "member_00.json").write_text(json.dumps({"member": 0, "n_train": 3, "subset_sha": "0" * 16}))
    pool = EnsemblePool(ScalingMember, "regression", {}, 1, 0)
    m = ScalingMember("regression")
    m.y_mean = None
    pool.members = [m]
    with pytest.raises(ValueError, match="cannot reconstruct"):
        B._restore_target_scaling(
            pool, md, smiles, [0.0] * len(smiles), {"kind": "regression", "base_seed": 0}
        )


def test_chemprop_loads_legacy_sidecar_on_cpu_and_forces_cpu_accelerator(tmp_path):
    pytest.importorskip("chemprop")
    from ml.train.chemprop_member import ChempropMember

    m = make_molecules(20, 5)
    mem = ChempropMember("regression", max_epochs=1, hidden_dim=16, batch_size=8).fit(
        m, regression_labels(m), 0
    )
    mem.save(tmp_path / "m.ckpt")
    (tmp_path / "m.chemprop.json").unlink()
    (tmp_path / "m.json").write_text(json.dumps({"member": 0}))  # legacy sidecar: no kind/params/y_*
    loaded = ChempropMember.load(tmp_path / "m.ckpt", "regression", {"hidden_dim": 16, "accelerator": "auto"})
    assert loaded.y_mean is None and loaded._hp()["accelerator"] == "cpu"
    with pytest.raises(RuntimeError, match="y_mean"):
        loaded.predict(m[:2])
    loaded.y_mean, loaded.y_std = mem.y_mean, mem.y_std
    assert np.allclose(loaded.predict(m[:4]), mem.predict(m[:4]), atol=1e-5)
