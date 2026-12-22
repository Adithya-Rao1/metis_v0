from backend.mdprep import exports
from backend.mdprep.changelog import ChangeLog


def _work(tmp_path):
    (tmp_path / "sys.prmtop").write_text("prmtop")
    (tmp_path / "sys.inpcrd").write_text("inpcrd")
    return tmp_path


def test_amber_folder_has_inputs_and_a_run_script(tmp_path):
    out = exports.write_amber(_work(tmp_path), 310.0, 2.0, ChangeLog())
    assert {f.name for f in out.iterdir()} == {"system.prmtop", "system.rst7", "min.in", "equil.in", "prod.in", "run.sh"}
    assert "temp0=310.0" in (out / "equil.in").read_text()
    assert "nstlim=1000000" in (out / "prod.in").read_text()
    assert (out / "system.rst7").read_text() == "inpcrd"
    assert (out / "run.sh").stat().st_mode & 0o111


def test_openmm_folder_reads_the_amber_files(tmp_path):
    out = exports.write_openmm(_work(tmp_path), 300.0, 1.0, ChangeLog())
    script = (out / "run_openmm.py").read_text()
    compile(script, "run_openmm.py", "exec")
    assert "TEMP, PROD_NS = 300.0, 1.0" in script
    assert {f.name for f in out.iterdir()} == {"system.prmtop", "system.rst7", "run_openmm.py"}


def test_restraints_leave_water_ions_and_lipids_free():
    for name in ("WAT", "Na+", "Cl-", "K+", "PA", "PC", "OL"):
        assert name in exports.FIXED
