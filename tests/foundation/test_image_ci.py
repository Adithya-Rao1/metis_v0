"""Wave 9: static facts about the CPU image and its CI workflow. No docker daemon is needed (none exists on the dev machine);
the real build, scan and smoke test run in .github/workflows/image.yml."""

import re
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
DOCKERFILE = (ROOT / "deploy" / "Dockerfile").read_text()
WORKFLOWS = ROOT / ".github" / "workflows"
IMAGE_TEXT = (WORKFLOWS / "image.yml").read_text()
IMAGE = yaml.safe_load(IMAGE_TEXT)
TOOLS_ENV = (ROOT / "deploy" / "tools-environment.yml").read_text()
ML_CPU = (ROOT / "deploy" / "requirements-admet-cpu.txt").read_text()


def _instructions(name: str) -> list[str]:
    return [ln for ln in DOCKERFILE.splitlines() if ln.startswith(name)]


def test_no_leadstudio_copy_and_no_secrets():
    assert "leadstudio" not in " ".join(_instructions("COPY") + _instructions("ADD"))
    assert not re.search(r"^(ENV|ARG)[^\n]*(SECRET|PASSWORD|TOKEN)", DOCKERFILE, re.M)


def test_runs_as_10001_with_healthcheck_and_expose():
    users = _instructions("USER")
    assert users and users[-1] == "USER 10001:10001"  # the last USER wins: the final stage is unprivileged
    assert _instructions("HEALTHCHECK") and "/health" in DOCKERFILE
    final = DOCKERFILE.rsplit("FROM ", 1)[1]
    assert "USER 10001:10001" in final


def test_base_images_use_exact_tags_never_latest():
    froms = re.findall(r"^FROM (\S+)", DOCKERFILE, re.M)
    assert len(froms) >= 3
    for ref in froms:
        assert ":" in ref and not ref.endswith(":latest"), ref
        assert re.search(r":\d+\.\d+(\.\d+)?[-\w.]*$", ref) or "@sha256:" in ref, ref


def test_final_stage_has_no_build_tools():
    final = DOCKERFILE.rsplit("FROM ", 1)[1]
    assert not re.search(
        r"\b(build-essential|gcc|g\+\+|cmake|make|git|curl|wget)\b", final.replace("# ", "#")
    )
    assert "apt-get install -y --no-install-recommends" in final and "rm -rf /var/lib/apt/lists" in final


def test_dockerfile_installs_the_named_tools_in_their_own_prefix():
    for pkg in ("ambertools", "gromacs", "fpocket"):
        assert re.search(rf"^\s*- {pkg}=\d+\.\d+", TOOLS_ENV, re.M), pkg  # exact versions
    assert "conda-forge" in TOOLS_ENV and "micromamba" in DOCKERFILE
    for exe in ("tleap", "antechamber", "sqm", "gmx", "fpocket"):
        assert exe in DOCKERFILE, exe
    assert "AMBERHOME=/opt/tools" in DOCKERFILE
    # the tools env (numpy<2) is a separate prefix. Its REAL bin dir is on PATH, after the venv's, so its conda python never
    # shadows the app's. Symlinks to it do not work: AmberTools' tleap/antechamber/parmchk2 derive AMBERHOME from their own path.
    path_line = next(ln for ln in DOCKERFILE.splitlines() if "PATH=" in ln)
    assert (
        re.search(r"PATH=/opt/venv/bin:/opt/tools/bin:\$PATH", path_line) and "metis-tools" not in DOCKERFILE
    )
    assert not re.search(r"\bln -s", DOCKERFILE)
    assert "METIS_FPOCKET=/opt/tools/bin/fpocket" in DOCKERFILE
    for exe in (
        "memembed",
        "packmol-memgen",
    ):  # the membrane flow needs both; the old symlink list had neither
        assert exe in DOCKERFILE, exe
    assert re.search(r"^\s*- python=3\.12$", TOOLS_ENV, re.M)  # never the solver's newest python
    assert (
        "pdb2pqr" in (ROOT / "requirements.txt").read_text()
        and "propka" in (ROOT / "requirements.txt").read_text()
    )
    assert "requirements-md.txt" in DOCKERFILE


def test_torch_comes_from_the_cpu_index_and_everything_is_pinned():
    assert re.search(r"--index-url https://download\.pytorch\.org/whl/cpu torch==\d+\.\d+\.\d+", DOCKERFILE)
    assert not re.search(r"cu1\d\d|nvidia|cuda", DOCKERFILE.lower().replace("# ", ""))
    torch_pin = re.search(r"^torch==([\d.]+)$", ML_CPU, re.M)
    assert torch_pin and f"torch=={torch_pin.group(1)}" in DOCKERFILE  # the two pins stay in step
    assert re.search(r"^chemprop==2\.\d+\.\d+$", ML_CPU, re.M)  # chemprop v2 (admet/train/chemprop_member.py)
    for rel in ("requirements-md.txt", "deploy/requirements-admet-cpu.txt"):
        for ln in (ROOT / rel).read_text().splitlines():
            ln = ln.split("#")[0].strip()
            if ln:
                assert re.fullmatch(r"[A-Za-z0-9_.\[\]-]+==[\w.]+", ln), (rel, ln)


def test_image_workflow_has_build_scan_sbom_audit_and_smoke_steps():
    assert re.search(r"docker build -f deploy/Dockerfile", IMAGE_TEXT)
    assert "image-ref:" in IMAGE_TEXT and "HIGH,CRITICAL" in IMAGE_TEXT and 'exit-code: "1"' in IMAGE_TEXT
    assert "ignore-unfixed: true" in IMAGE_TEXT
    assert "format: cyclonedx" in IMAGE_TEXT and "actions/upload-artifact@" in IMAGE_TEXT
    assert (
        "pip-audit" in IMAGE_TEXT
        and "requirements-md.txt" in IMAGE_TEXT
        and "requirements-admet-cpu.txt" in IMAGE_TEXT
    )
    assert "/health" in IMAGE_TEXT and "--read-only" in IMAGE_TEXT
    assert "secrets." not in IMAGE_TEXT and "pull_request_target" not in IMAGE_TEXT


def test_every_workflow_job_declares_least_privilege_permissions():
    for wf in sorted(WORKFLOWS.glob("*.yml")):
        data = yaml.safe_load(wf.read_text())
        assert data["permissions"] == {"contents": "read"}, wf.name
        for name, job in data["jobs"].items():
            perms = job.get("permissions", data["permissions"])
            assert perms.get("contents") == "read", (wf.name, name)
            assert not {k for k, v in perms.items() if v == "write"}, (wf.name, name)
    assert all("permissions" in j for j in IMAGE["jobs"].values())


def test_no_workflow_uses_a_floating_action_ref():
    for wf in sorted(WORKFLOWS.glob("*.yml")):
        for ref in re.findall(r"uses:\s*(\S+)", wf.read_text()):
            assert not re.search(r"@(main|master|latest|HEAD)$", ref), (wf.name, ref)
            assert re.search(r"@[0-9a-f]{40}$", ref), (
                wf.name,
                ref,
            )  # full commit SHA (verified, with the tag in a comment)


def test_dockerignore_keeps_secret_files_and_dev_trees_out_of_the_context():
    ignore = (ROOT / ".dockerignore").read_text()
    for pat in (".env", "*.pem", "*.key", "tests", "web"):
        assert pat in ignore.splitlines(), pat
