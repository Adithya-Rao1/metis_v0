"""The standard flow must write exactly the files it always wrote; a Protocol changes only the lines it names."""

from __future__ import annotations

from pathlib import Path

import pytest

from backend.mdprep import advanced as adv
from backend.mdprep import gromacs
from backend.mdprep.changelog import ChangeLog

GOLDEN = Path(__file__).parent / "golden"
TOP = """[ moleculetype ]
; Name nrexcl
PROT 3
[ atoms ]
; nr type resnr residue atom cgnr charge mass
1 CT 1 ALA N 1 -0.5 14.0
2 CT 1 ALA CA 2 0.5 12.0
[ molecules ]
PROT 1
"""
CASES = {"soluble_default": (False, 100.0, 303.15), "membrane_default": (True, 50.0, 310.0), "short_cold": (False, 5.0, 280.0)}


def _write(tmp_path, args, protocol=None):
    (tmp_path / "system.top").write_text(TOP)
    log = ChangeLog()
    gromacs.write_protocol(tmp_path, *args, log, protocol=protocol)
    return log


@pytest.mark.parametrize("case", sorted(CASES))
def test_default_protocol_is_byte_identical_to_the_golden_files(tmp_path, case):
    log = _write(tmp_path, CASES[case])
    for f in sorted((GOLDEN / case).iterdir()):
        got = log.to_markdown() if f.name == "changelog.md" else (tmp_path / f.name).read_text()
        assert got == f.read_text(), f.name


@pytest.mark.parametrize("case", sorted(CASES))
def test_an_empty_protocol_object_equals_the_standard_flow(tmp_path, case):
    log = _write(tmp_path, CASES[case], adv.Protocol())
    for f in sorted((GOLDEN / case).iterdir()):
        got = log.to_markdown() if f.name == "changelog.md" else (tmp_path / f.name).read_text()
        assert got == f.read_text(), f.name


def _lines(path: Path) -> list[str]:
    return path.read_text().splitlines()


def test_each_knob_changes_only_its_own_lines(tmp_path):
    base = tmp_path / "base"
    base.mkdir()
    _write(base, CASES["soluble_default"])
    new = tmp_path / "new"
    new.mkdir()
    proto = adv.Protocol(thermostat=adv.Thermostat(type="nose-hoover", tau_t_ps=2.0), seed=7)
    _write(new, CASES["soluble_default"], proto)
    for name in ("nvt", "npt1", "prod"):
        a, b = _lines(base / f"{name}.mdp"), _lines(new / f"{name}.mdp")
        diff = {(x, y) for x, y in zip(a, b, strict=True) if x != y}
        assert len(a) == len(b)
        assert ("tcoupl = V-rescale", "tcoupl = Nose-Hoover") in diff
        assert ("tau_t = 1.0 1.0", "tau_t = 2.0 2.0") in diff
    assert "gen_seed = 7" in (new / "nvt.mdp").read_text() and "gen_seed = 20260101" in (base / "nvt.mdp").read_text()
    assert (new / "em.mdp").read_text() == (base / "em.mdp").read_text()  # minimization has no thermostat or seed


def test_custom_stages_get_names_a_stages_file_and_a_matching_run_script(tmp_path):
    proto = adv.Protocol(equil=[adv.EquilStage(ns=0.05, ensemble="NVT", restraint_fc=500), adv.EquilStage(ns=0.1, ensemble="NPT", restraint_fc=100)])
    _write(tmp_path, CASES["soluble_default"], proto)
    import json

    assert json.loads((tmp_path / "stages.json").read_text()) == ["em", "eq1", "eq2", "prod"]
    assert "for s in eq1 eq2 prod; do" in (tmp_path / "run.sh").read_text()
    assert not (tmp_path / "npt4.mdp").exists()
    eq1, eq2 = (tmp_path / "eq1.mdp").read_text(), (tmp_path / "eq2.mdp").read_text()
    assert "nsteps = 25000" in eq1 and "pcoupl = no" in eq1 and "gen_vel = yes" in eq1 and "POSRES_FC=500" in eq1
    assert "nsteps = 50000" in eq2 and "pcoupl = C-rescale" in eq2 and "gen_vel = no" in eq2 and "POSRES_FC=100" in eq2


def test_production_options(tmp_path):
    proto = adv.Protocol(
        prod=adv.Prod(ns=2.0, dt_fs=1, restraint_fc=0),
        barostat=adv.Barostat(type="parrinello-rahman", tau_p_ps=10.0, pressure_bar=1.5),
        output=adv.Output(xtc_every_ps=100.0, energy_every_ps=4.0),
    )
    _write(tmp_path, CASES["soluble_default"], proto)
    prod = (tmp_path / "prod.mdp").read_text()
    assert "dt = 0.001" in prod and "nsteps = 2000000" in prod and "nstxout-compressed = 100000" in prod
    assert "pcoupl = Parrinello-Rahman" in prod and "tau_p = 10.0" in prod and "ref_p = 1.5" in prod
    assert "nstenergy = 2000" in prod
    assert "pcoupl = C-rescale" in (tmp_path / "npt1.mdp").read_text()  # equilibration keeps the safe barostat


def test_no_restraints_drops_every_define_line(tmp_path):
    _write(tmp_path, CASES["soluble_default"], adv.Protocol(restraints=adv.Restraints(selection="none")))
    for f in tmp_path.glob("*.mdp"):
        assert "define" not in f.read_text(), f.name


def test_mdp_overrides_replace_or_append_and_nothing_else(tmp_path):
    proto = adv.Protocol(mdp_overrides={"nstcalcenergy": "50", "pme_order": "6"})
    _write(tmp_path, CASES["soluble_default"], proto)
    prod = (tmp_path / "prod.mdp").read_text()
    assert "nstcalcenergy = 50" in prod and "pme-order = 6" in prod
    assert prod.count("pme-order") == 1


@pytest.mark.parametrize(
    "key,val",
    [("include", "x"), ("define", "-DFOO"), ("nsteps", "5"), ("tinit", "0"), ("nstcalcenergy", "0"), ("rvdw", "2.0"), ("constraints", "none"), ("pme-order", "9.5"), ("comm-mode", "x;y"), ("nstcomm", "1e2")],
)
def test_mdp_overrides_refuse_unlisted_keys_and_bad_values(key, val):
    with pytest.raises(ValueError):
        adv.check_mdp_overrides({key: val})


def test_output_volume_limit():
    adv.check_output_volume(100.0, 50.0)
    with pytest.raises(ValueError):
        adv.check_output_volume(2000.0, 1.0)
