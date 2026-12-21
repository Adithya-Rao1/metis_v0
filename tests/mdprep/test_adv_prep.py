"""Structure edits on PDB text: the right atoms change, wrong requests say why, nothing silently does nothing."""

import pytest

from backend.mdprep import adv_prep
from backend.mdprep import advanced as adv
from backend.mdprep.changelog import ChangeLog


def _atom(i, name, res, chain, num, x, y=0.0, z=0.0, el=None):
    el = el or name.lstrip("0123456789")[0]
    return f"ATOM  {i:5d} {name:<4} {res:>3} {chain}{num:4d}    {x:8.3f}{y:8.3f}{z:8.3f}  1.00  0.00          {el:>2}"


def _pdb():
    L, n = [], 0

    def add(*a, **k):
        nonlocal n
        n += 1
        L.append(_atom(n, *a, **k))

    for name, x in (("N", 0), ("CA", 1), ("C", 2), ("O", 3), ("CB", 4), ("CG", 5), ("ND1", 6), ("HD1", 6.5), ("HE2", 7)):
        add(name, "HIS", "A", 1, x)
    for name, x in (("N", 0), ("CA", 1), ("C", 2), ("O", 3), ("CB", 4), ("SG", 5), ("HG", 5.5)):
        add(name, "CYS", "A", 2, x, 3.0)
    for name, x in (("N", 0), ("CA", 1), ("C", 2), ("O", 3), ("CB", 4), ("SG", 5)):
        add(name, "CYS", "A", 3, x, 3.0 + (0 if name != "SG" else 0), 2.05 if name == "SG" else 0.0)
    for name, x in (("N", 0), ("CA", 1), ("C", 2), ("O", 3), ("CB", 4), ("CG", 5), ("CD1", 6)):
        add(name, "LEU", "A", 4, x, 8.0)
    return "\n".join(L) + "\nEND\n"


@pytest.fixture
def pdb(tmp_path):
    p = tmp_path / "in.pdb"
    p.write_text(_pdb())
    return p


def _names(path, num):
    return [(ln[12:16].strip(), ln[17:20]) for ln in path.read_text().splitlines() if ln.startswith("ATOM") and int(ln[22:26]) == num]


def test_protonation_renames_and_drops_titratable_hydrogens(pdb, tmp_path):
    out, log = tmp_path / "o.pdb", ChangeLog()
    adv_prep.apply_protonation(pdb, out, [adv.Protonation(chain="A", resnum=1, state="HID")], log)
    atoms = _names(out, 1)
    assert all(r == "HID" for _, r in atoms) and not any(n in {"HD1", "HE2"} for n, _ in atoms)
    assert log.warnings and "HIS to HID" in str(log.warnings[0].items)


@pytest.mark.parametrize("state,res", [("ASH", 1), ("HIP", 4), ("HID", 2)])
def test_protonation_refuses_impossible_states(pdb, tmp_path, state, res):
    with pytest.raises(adv_prep.AdvError):
        adv_prep.apply_protonation(pdb, tmp_path / "o.pdb", [adv.Protonation(chain="A", resnum=res, state=state)], ChangeLog())


def test_protonation_missing_residue_names_it(pdb, tmp_path):
    with pytest.raises(adv_prep.AdvError, match="A99"):
        adv_prep.apply_protonation(pdb, tmp_path / "o.pdb", [adv.Protonation(chain="A", resnum=99, state="HID")], ChangeLog())


def test_cyx_changes_must_use_the_disulfide_setting(pdb, tmp_path):
    with pytest.raises(adv_prep.AdvError, match="disulfide"):
        adv_prep.apply_protonation(pdb, tmp_path / "o.pdb", [adv.Protonation(chain="A", resnum=2, state="CYX")], ChangeLog())


def test_mutation_cuts_the_side_chain_and_renames(pdb, tmp_path):
    out, log = tmp_path / "o.pdb", ChangeLog()
    adv_prep.apply_mutations(pdb, out, [adv.Mutation(chain="A", resnum=4, to="ALA")], log)
    assert _names(out, 4) == [("N", "ALA"), ("CA", "ALA"), ("C", "ALA"), ("O", "ALA"), ("CB", "ALA")]
    gly = tmp_path / "g.pdb"
    adv_prep.apply_mutations(pdb, gly, [adv.Mutation(chain="A", resnum=4, to="GLY")], ChangeLog())
    assert [n for n, _ in _names(gly, 4)] == ["N", "CA", "C", "O"]
    serials = [int(ln[6:11]) for ln in gly.read_text().splitlines() if ln.startswith("ATOM")]
    assert serials == list(range(1, len(serials) + 1))
    assert "model" in str(log.warnings[0].items).lower()


def test_mutation_errors(pdb, tmp_path):
    with pytest.raises(adv_prep.AdvError, match="already LEU"):
        adv_prep.apply_mutations(pdb, tmp_path / "o.pdb", [adv.Mutation(chain="A", resnum=4, to="LEU")], ChangeLog())
    with pytest.raises(adv_prep.AdvError, match="not in the selected chains"):
        adv_prep.apply_mutations(pdb, tmp_path / "o.pdb", [adv.Mutation(chain="B", resnum=4, to="ALA")], ChangeLog())


def test_disulfide_auto_detects_and_renames(pdb, tmp_path):
    out = tmp_path / "o.pdb"
    pairs, far = adv_prep.plan_disulfides(pdb, out, adv.Disulfides(mode="auto"), ChangeLog())
    assert pairs == [(("A", 2), ("A", 3))] and far == []
    assert all(r == "CYX" for _, r in _names(out, 2)) and "HG" not in [n for n, _ in _names(out, 2)]


def test_disulfide_none_keeps_cysteines_free(pdb, tmp_path):
    out = tmp_path / "o.pdb"
    pairs, _ = adv_prep.plan_disulfides(pdb, out, adv.Disulfides(mode="none"), ChangeLog())
    assert pairs == [] and all(r == "CYS" for _, r in _names(out, 2))


def test_disulfide_explicit_validation(pdb, tmp_path):
    ok = adv.Disulfides(mode="explicit", pairs=[[adv.ResRef(chain="A", resnum=2), adv.ResRef(chain="A", resnum=3)]])
    pairs, _ = adv_prep.plan_disulfides(pdb, tmp_path / "o.pdb", ok, ChangeLog())
    assert pairs == [(("A", 2), ("A", 3))]
    bad = adv.Disulfides(mode="explicit", pairs=[[adv.ResRef(chain="A", resnum=1), adv.ResRef(chain="A", resnum=3)]])
    with pytest.raises(adv_prep.AdvError, match="not a cysteine"):
        adv_prep.plan_disulfides(pdb, tmp_path / "o.pdb", bad, ChangeLog())


def test_bond_commands_use_simulation_numbering():
    rm = [["A", None, "ACE"], ["A", 10, "CYX"], ["A", 11, "ALA"], ["A", 40, "CYX"], ["A", None, "NME"]]
    assert adv_prep.bond_commands([(("A", 10), ("A", 40))], rm) == ["bond SYS.2.SG SYS.4.SG"]
    with pytest.raises(adv_prep.AdvError):
        adv_prep.bond_commands([(("A", 10), ("A", 99))], rm)


def test_termini_overrides():
    spec = adv.AdvancedSpec(termini=[adv.Terminus(chain="A", n="cap", c="charged")])
    log = ChangeLog()
    assert adv_prep.termini_overrides(spec, {"A": (False, True)}, log) == {"A": (True, False)}
    with pytest.raises(adv_prep.AdvError):
        adv_prep.termini_overrides(adv.AdvancedSpec(termini=[adv.Terminus(chain="Z")]), {"A": (False, False)}, log)
