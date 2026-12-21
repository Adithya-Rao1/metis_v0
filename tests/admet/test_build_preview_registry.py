"""scripts/build_preview_registry.py: ships only the chosen models, checks hashes, never touches the source."""

import importlib.util
import json
import pathlib

import pytest

SPEC = importlib.util.spec_from_file_location(
    "build_preview_registry",
    pathlib.Path(__file__).resolve().parents[2] / "scripts" / "build_preview_registry.py",
)
bpr = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(bpr)

ENDPOINTS = ("logd_oadmet", "ksol_oadmet", "mppb_oadmet", "mlm_clint_oadmet")


def _src(tmp_path, bad_hash=()):
    src = tmp_path / "train"
    models = {}
    for ep in ENDPOINTS:
        b = src / "artifacts" / ep / "v1"
        (b / "members").mkdir(parents=True)
        (b / "members" / "m0.ckpt").write_text(ep)
        (b / "meta.json").write_text("{}")
        models[ep] = {
            "bundle_dir": f"artifacts/{ep}/v1",
            "weights_sha256": "wrong" if ep in bad_hash else ep,
            "card": {"endpoint": ep},
        }
    (src / "manifest.json").write_text(json.dumps({"schema": 1, "models": models}))
    return src


def _verify(bundle):
    return (bundle / "members" / "m0.ckpt").read_text()  # stand-in hash: the file text is the endpoint name


def test_only_the_shipped_models_are_written_and_the_source_is_untouched(tmp_path):
    src = _src(tmp_path)
    before = (src / "manifest.json").read_text()
    out = bpr.build(src, tmp_path / "preview", verify=_verify)
    assert out == list(bpr.SHIPPED)
    m = json.loads((tmp_path / "preview" / "manifest.json").read_text())
    assert set(m["models"]) == set(bpr.SHIPPED) and m["schema"] == 1
    assert not (tmp_path / "preview" / "artifacts" / "mlm_clint_oadmet").exists()
    assert (tmp_path / "preview" / "artifacts" / "logd_oadmet" / "v1" / "members" / "m0.ckpt").is_file()
    assert (src / "manifest.json").read_text() == before and (src / "artifacts" / "mlm_clint_oadmet").exists()


def test_a_hash_mismatch_refuses_and_leaves_the_destination_as_it_was(tmp_path):
    src = _src(tmp_path, bad_hash=("ksol_oadmet",))
    dst = tmp_path / "preview"
    dst.mkdir()
    (dst / "keep.txt").write_text("old")
    with pytest.raises(bpr.BuildRefused, match="ksol_oadmet"):
        bpr.build(src, dst, verify=_verify)
    assert (dst / "keep.txt").read_text() == "old" and not (tmp_path / "preview.tmp").exists()


def test_an_unpublished_endpoint_is_refused(tmp_path):
    with pytest.raises(bpr.BuildRefused, match="not published"):
        bpr.build(_src(tmp_path), tmp_path / "preview", ("logd_oadmet", "nope_oadmet"), verify=_verify)


def test_a_rebuild_replaces_the_old_output(tmp_path):
    src = _src(tmp_path)
    bpr.build(src, tmp_path / "preview", verify=_verify)
    bpr.build(src, tmp_path / "preview", ("logd_oadmet",), verify=_verify)
    assert set(json.loads((tmp_path / "preview" / "manifest.json").read_text())["models"]) == {"logd_oadmet"}
    assert not (tmp_path / "preview.old").exists()


@pytest.mark.parametrize("rel", ["/etc", "../x", "other/dir"])
def test_a_bundle_path_outside_artifacts_is_refused(tmp_path, rel):
    src = _src(tmp_path)
    mp = src / "manifest.json"
    m = json.loads(mp.read_text())
    m["models"]["logd_oadmet"]["bundle_dir"] = rel
    mp.write_text(json.dumps(m))
    with pytest.raises(bpr.BuildRefused, match="not under artifacts"):
        bpr.build(src, tmp_path / "preview", verify=_verify)


def test_source_and_destination_must_be_separate(tmp_path):
    src = _src(tmp_path)
    with pytest.raises(bpr.BuildRefused, match="separate"):
        bpr.build(src, src / "inner", verify=_verify)
    assert bpr.main(["--src", str(src), "--dst", str(tmp_path / "p"), "--models", "nope"]) == 1
