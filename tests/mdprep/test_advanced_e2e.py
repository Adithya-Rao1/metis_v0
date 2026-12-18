"""Advanced preparation with the real tools (tleap, pdb2pqr, antechamber, parmed). Skipped where they are missing."""

import json
import sys
from pathlib import Path

import pytest

from backend.mdprep import advanced as adv
from backend.mdprep import prepare, tools

pytestmark = pytest.mark.skipif(bool(tools.missing(tools.PREP_NEEDS)), reason="MD preparation tools are not installed")
sys.path.insert(0, str(Path(__file__).parents[1] / "dockprep"))
ERLOTINIB = "COCCOc1cc2ncnc(Nc3cccc(c3)C#C)c2cc1OCCOC"


def _opts(tmp_path, pdb: str, spec, **kw):
    from _fixtures import build_1m17_like  # noqa: F401

    src = tmp_path / "in.pdb"
    src.write_text(pdb)
    return prepare.Options(source=str(src), out=tmp_path / "out", ligand="AQ4", ligand_smiles=ERLOTINIB, prod_ns=0.1, advanced=spec, **kw)


def _first(pdb: str, res: str):
    for ln in pdb.splitlines():
        if ln.startswith("ATOM") and ln[17:20] == res:
            return ln[21], int(ln[22:26])
    pytest.skip(f"no {res} in the fixture")


@pytest.fixture(scope="module")
def pdb():
    from _fixtures import build_1m17_like

    return build_1m17_like()


def test_edits_protonation_mutation_waters_protocol(tmp_path, pdb):
    hc, hn = _first(pdb, "HIS")
    lc, ln_ = _first(pdb, "LEU")
    spec = adv.AdvancedSpec(
        protonation=[adv.Protonation(chain=hc, resnum=hn, state="HIP")],
        mutations=[adv.Mutation(chain=lc, resnum=ln_, to="ALA")],
        water=adv.Water(mode="all"),
        protocol=adv.Protocol(
            equil=[adv.EquilStage(ns=0.01, ensemble="NVT", restraint_fc=500), adv.EquilStage(ns=0.01, ensemble="NPT", restraint_fc=100)],
            thermostat=adv.Thermostat(type="nose-hoover", tau_t_ps=2.0),
            prod=adv.Prod(ns=0.1),
        ),
    )
    log = prepare.prepare(_opts(tmp_path, pdb, spec))
    out = tmp_path / "out"
    for f in ("system.top", "system.gro", "run.sh", "stages.json", "recipe.json", "eq1.mdp", "eq2.mdp", "prod.mdp"):
        assert (out / f).exists(), f
    assert json.loads((out / "stages.json").read_text()) == ["em", "eq1", "eq2", "prod"]
    rm = json.loads((out / "residue_map.json").read_text())
    assert [r for r in rm if r[0] == hc and r[1] == hn][0][2] == "HIP"
    assert [r for r in rm if r[0] == lc and r[1] == ln_][0][2] == "ALA"
    md = log.to_markdown()
    assert "Protonation overrides" in md and "Point mutations" in md and "Kept crystal waters" in md
    assert "Nose-Hoover" in (out / "eq1.mdp").read_text()


def test_disulfide_none_and_termini_cap(tmp_path, pdb):
    c, _ = _first(pdb, "ALA")
    spec = adv.AdvancedSpec(disulfides=adv.Disulfides(mode="none"), termini=[adv.Terminus(chain=c, n="cap", c="cap")])
    log = prepare.prepare(_opts(tmp_path, pdb, spec))
    rm = json.loads((tmp_path / "out" / "residue_map.json").read_text())
    names = [r[2] for r in rm if r[0] == c]
    assert names[0] == "ACE" and names[-1] == "NME"
    assert "Terminus overrides" in log.to_markdown() or "ACE" in log.to_markdown()


def test_bad_requests_are_refused_with_a_message(tmp_path, pdb):
    spec = adv.AdvancedSpec(mutations=[adv.Mutation(chain="Z", resnum=1, to="ALA")])
    with pytest.raises(Exception, match="not in the selected chains"):
        prepare.prepare(_opts(tmp_path, pdb, spec))
