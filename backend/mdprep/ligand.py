"""Ligand side of preparation: template SMILES, bond orders and hydrogens from the structure's own coordinates, then
AM1-BCC charges and GAFF or GAFF2 parameters with antechamber (AmberTools)."""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import gemmi
from rdkit import Chem
from rdkit.Chem import AllChem

from . import fetch
from .changelog import ChangeLog
from .errors import MdprepError
from .forcefields import LigandFF, resolve
from .inspect import LigandSite
from .limits import MAX_LIGAND_HEAVY_ATOMS


def chem_comp_smiles(comp_id: str, cache: Path) -> str:
    """SMILES of a PDB chemical component (the OpenEye canonical form when present)."""
    f = cache / f"{comp_id}.cif"
    if not f.exists():
        fetch.fetch_component(comp_id, cache)
    doc = gemmi.cif.read(str(f))
    block = doc.sole_block() if len(doc) == 1 else doc[0]
    tbl = block.find("_pdbx_chem_comp_descriptor.", ["type", "program", "descriptor"])
    best = None
    for row in tbl:
        if row[0] in ("SMILES_CANONICAL", "SMILES"):
            smi = gemmi.cif.as_string(row[2])
            if "OpenEye" in row[1]:
                return smi
            best = best or smi
    if best is None:
        raise RuntimeError(
            f"No SMILES found for chemical component {comp_id}; pass one with --ligand-smiles."
        )
    return best


def _heavy_pdb(st: gemmi.Structure, site: LigandSite, out: Path) -> None:
    for ch in st[0]:
        for r in ch:
            if (
                ch.name == site.chain
                and r.het_flag == "H"
                and r.name == site.resname
                and r.seqid.num == site.seqid
            ):
                new = gemmi.Structure()
                m = gemmi.Model("1")
                c = gemmi.Chain("L")
                c.add_residue(r)
                m.add_chain(c)
                new.add_model(m)
                new.write_pdb(str(out))
                return
    raise RuntimeError(f"ligand {site} not found")


def prepare_ligands(
    st: gemmi.Structure,
    sites: list[LigandSite],
    smiles: str,
    workdir: Path,
    changes: ChangeLog,
    ff: LigandFF | None = None,
) -> None:
    """Writes lig/LIG.{mol2,frcmod,lib} and ligands.pdb (every copy, resname LIG, shared atom names)."""
    ff = ff or resolve().ligand
    lig = workdir / "lig"
    lig.mkdir(exist_ok=True)
    template = Chem.MolFromSmiles(smiles)
    if template is None:
        raise RuntimeError(f"Could not parse ligand SMILES {smiles!r}")
    heavy = template.GetNumAtoms()
    if not 1 <= heavy <= MAX_LIGAND_HEAVY_ATOMS:
        raise MdprepError(
            "ligand_too_large", f"The ligand must have 1 to {MAX_LIGAND_HEAVY_ATOMS} heavy atoms.", 422
        )
    charge = Chem.GetFormalCharge(template)
    mols = []
    for i, s in enumerate(sites, 1):
        raw = lig / f"copy{i}_raw.pdb"
        _heavy_pdb(st, s, raw)
        m = Chem.MolFromPDBFile(str(raw), removeHs=True, proximityBonding=True)
        if m is None or m.GetNumAtoms() != heavy:
            raise RuntimeError(
                f"Ligand copy {i} ({s.resname}) has {0 if m is None else m.GetNumAtoms()} modeled heavy atoms but the "
                f"SMILES has {heavy}: the coordinates are incomplete or the SMILES is for a different species."
            )
        m = AllChem.AssignBondOrdersFromTemplate(template, m)
        match = template.GetSubstructMatch(m)
        m = Chem.RenumberAtoms(m, [match.index(k) for k in range(heavy)])
        mols.append(Chem.AddHs(m, addCoords=True))
    ref = lig / "ref.sdf"
    Chem.MolToMolFile(mols[0], str(ref))
    if shutil.which("antechamber") is None:
        raise RuntimeError("antechamber (AmberTools) is not installed; it is required for ligand parameters.")
    cmds = [
        [
            "antechamber",
            "-i",
            "ref.sdf",
            "-fi",
            "sdf",
            "-o",
            "LIG.mol2",
            "-fo",
            "mol2",
            "-c",
            "bcc",
            "-nc",
            str(charge),
            "-at",
            ff.atom_type,
            "-rn",
            "LIG",
            "-pf",
            "y",
        ],
        ["parmchk2", "-i", "LIG.mol2", "-f", "mol2", "-o", "LIG.frcmod", "-s", ff.atom_type],
    ]
    for c in cmds:
        r = subprocess.run(c, cwd=lig, capture_output=True, text=True)
        (lig / f"{c[0]}.log").write_text(r.stdout + r.stderr)
    if not (lig / "LIG.mol2").exists():
        raise RuntimeError(
            "antechamber failed (see lig/antechamber.log). Check that the ligand charge and SMILES are right."
        )
    names, qs, inatoms = [], [], False
    lines = (lig / "LIG.mol2").read_text().splitlines()
    for ln in lines:
        if ln.startswith("@<TRIPOS>ATOM"):
            inatoms = True
            continue
        if ln.startswith("@<TRIPOS>"):
            inatoms = False
        if inatoms and ln.strip():
            f = ln.split()
            names.append(f[1])
            qs.append(float(f[8]))
    resid = sum(qs) - charge
    if abs(resid) > 1e-5:  # antechamber rounds to 6 decimals; spread the residue so the net charge is exact
        out, inatoms = [], False
        for ln in lines:
            if ln.startswith("@<TRIPOS>ATOM"):
                inatoms = True
                out.append(ln)
                continue
            if ln.startswith("@<TRIPOS>"):
                inatoms = False
            if inatoms and ln.strip():
                f = ln.split()
                new = float(f[8]) - resid / len(qs)
                ln = ln[: ln.rindex(f[8])] + f"{new:.6f}"  # the charge is the last column
            out.append(ln)
        (lig / "LIG.mol2").write_text("\n".join(out) + "\n")
        changes.add(
            "Ligand",
            "Charge correction",
            [
                ("Method", "AM1-BCC"),
                ("Summed charge", f"{sum(qs):+.6f}"),
                ("Integer charge", f"{charge:+d}"),
                ("Residual", "spread over all atoms"),
            ],
        )
    (lig / "mklib.in").write_text(
        f"source {ff.leaprc}\nLIG = loadmol2 LIG.mol2\nloadamberparams LIG.frcmod\nsaveoff LIG LIG.lib\nquit\n"
    )
    subprocess.run(["tleap", "-f", "mklib.in"], cwd=lig, capture_output=True, text=True)
    out_pdb, serial = [], 1
    for i, m in enumerate(mols, 1):
        conf = m.GetConformer()
        for a in m.GetAtoms():
            p = conf.GetAtomPosition(a.GetIdx())
            out_pdb.append(
                f"HETATM{serial:5d} {names[a.GetIdx()]:<4} LIG L{i:4d}    {p.x:8.3f}{p.y:8.3f}{p.z:8.3f}  1.00  0.00          {a.GetSymbol():>2}"
            )
            serial += 1
        out_pdb.append("TER")
    (workdir / "ligands.pdb").write_text("\n".join(out_pdb) + "\nEND\n")
    frc = (lig / "LIG.frcmod").read_text()
    changes.add(
        "Ligand",
        "Parameterization",
        [
            ("Residue", sites[0].resname),
            ("Copies", len(sites)),
            ("Heavy atoms", heavy),
            ("Net charge", f"{charge:+d}"),
            ("Template SMILES", smiles),
            ("Charges", "AM1-BCC"),
            ("Atom types", ff.label),
            ("Missing parameters (parmchk2)", "flagged" if "ATTN" in frc else "none"),
        ],
    )
    changes.warn(
        "Ligand",
        "Protonation state",
        [
            ("Source", "deposited chemical component"),
            ("Predicted at target pH", "no"),
            ("To verify", "acids, amines, tautomers"),
            ("Override", "--ligand-smiles"),
        ],
    )
