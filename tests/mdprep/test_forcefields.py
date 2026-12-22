"""Force-field registry, request validation, membrane guard and the 4-site water rewrite."""

import pytest
from pydantic import ValidationError

from backend.mdprep import forcefields as ff
from backend.mdprep import gromacs
from backend.mdprep.prepare import Options, Refused, prepare
from backend.mdprep.router import PrepareReq

WATER_TOP = """[ moleculetype ]
; Name            nrexcl
WAT          3

[ atoms ]
;   nr       type  resnr residue  atom   cgnr    charge       mass  typeB    chargeB      massB
    1         OW      1    WAT      O      1 0.00000000  16.000000   ; qtot 0.000000
    2         HW      1    WAT     H1      2 0.52587000   1.008000   ; qtot 0.525870
    3         HW      1    WAT     H2      3 0.52587000   1.008000   ; qtot 1.051740
    4         EP      1    WAT    EPW      4 -1.05174000   0.000000   ; qtot 0.000000

[ bonds ]
;    ai     aj funct         c0         c1         c2         c3
      1      4     1   0.01053 462750.400000
      2      3     1   0.15136 462750.400000
      1      2     1   0.09572 462750.400000
      1      3     1   0.09572 462750.400000

[ system ]
"""


def test_defaults_are_the_established_set():
    c = ff.resolve()
    assert (c.protein.id, c.water.id, c.ligand.id) == ("ff14SB", "tip3p", "gaff2") and c.paired
    assert c.header() == "source leaprc.protein.ff14SB\nsource leaprc.water.tip3p\nsource leaprc.gaff2\n"


def test_every_listed_set_resolves_to_leaprc_files_and_a_box():
    for p in ff.PROTEIN:
        for w in ff.WATER:
            c = ff.resolve(p, w)
            assert c.protein.leaprc.startswith("leaprc.protein.") and c.water.box.endswith("BOX")


def test_each_protein_set_is_developed_with_a_listed_water():
    assert all(set(p.developed_with) <= set(ff.WATER) for p in ff.PROTEIN.values())
    assert not ff.resolve("ff19SB", "tip3p").paired and ff.resolve("ff19SB", "opc").paired


def test_unknown_names_are_rejected_with_the_valid_choices():
    with pytest.raises(ValueError, match="choose from ff14SB"):
        ff.resolve(protein="charmm36")
    with pytest.raises(ValidationError):
        PrepareReq(pdb_id="1M17", water_model="tip5p")


def test_catalog_lists_defaults_and_site_counts():
    cat = ff.catalog()
    assert cat["default"] == {"protein": "ff14SB", "water": "tip3p", "ligand": "gaff2"}
    assert {w["id"]: w["sites"] for w in cat["water"]}["opc"] == 4
    assert [f["id"] for f in cat["formats"]] == ["gromacs", "amber", "openmm"]


def test_membrane_systems_keep_the_default_set(tmp_path):
    with pytest.raises(Refused, match="Membrane"):
        prepare(Options(source="x.pdb", out=tmp_path, membrane=True, water_model="opc"))


def test_four_site_water_becomes_settle_plus_a_virtual_site(tmp_path):
    top = tmp_path / "system.top"
    top.write_text(WATER_TOP)
    assert gromacs._rigidify_four_site_water(top) is True
    out = top.read_text()
    assert "[ settles ]\n1 1 0.095720 0.151360" in out and "[ virtual_sites3 ]\n4 1 2 3 1 0.0898" in out
    assert "462750" not in out


def test_three_site_water_is_left_alone(tmp_path):
    top = tmp_path / "system.top"
    top.write_text("[ moleculetype ]\n; Name nrexcl\nWAT 3\n\n[ atoms ]\n")
    assert gromacs._rigidify_four_site_water(top) is False
