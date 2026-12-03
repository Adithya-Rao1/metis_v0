"""The deployed preview must not contain Lead Studio: not in the image, not in the static web build."""

import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def test_dockerfile_does_not_copy_leadstudio():
    lines = [
        ln for ln in (ROOT / "deploy/Dockerfile").read_text().splitlines() if not ln.lstrip().startswith("#")
    ]
    assert not any("leadstudio" in ln for ln in lines)


def test_web_build_leaves_out_lead_studio(tmp_path):
    out = tmp_path / "web"
    subprocess.run([str(ROOT / "scripts/build_web.sh"), str(out)], check=True, capture_output=True)  # noqa: S603 - fixed in-repo script and a tmp_path argument
    assert (out / "index.html").exists()
    assert not (out / "lead").exists()
    assert (ROOT / "web/lead/index.html").exists()  # the source is kept
