"""Orchestrator: inspect -> protein -> ligand -> assemble -> GROMACS bundle -> README with the change log."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

from . import build, fetch, gromacs, ligand, membrane, protein
from .changelog import ChangeLog
from .inspect import inspect, load


@dataclass
class Options:
    source: str  # PDB id or path to a .cif/.pdb file
    out: Path
    ligand: str | None = (
        None  # chemical component id to simulate (required when several ligand types are present)
    )
    ligand_smiles: str | None = None
    chains: list[str] | None = None
    ph: float = 7.0
    membrane: bool = False
    buffer: float = 12.0
    salt: float = 0.15
    temperature: float = 303.15
    prod_ns: float = 100.0
    strip_glycans: bool = False
    cache_dir: Path | None = None  # bilayer cache (membrane mode)
    extra: dict = field(default_factory=dict)


class Refused(Exception):
    """The entry contains something the tool will not guess at; the message says what and why."""


def prepare(o: Options) -> ChangeLog:
    log = ChangeLog()
    work = o.out
    work.mkdir(parents=True, exist_ok=True)
    src = Path(o.source) if o.source.endswith((".cif", ".pdb")) else fetch.fetch_entry(o.source, work)
    st = load(src)
    rep = inspect(st, o.source.upper(), o.strip_glycans)
    (work / "inspection.md").write_text(rep.to_markdown())
    if not rep.ok:
        raise Refused("\n".join(f"{k}: {v}" for k, v in rep.blockers))
    types = sorted({site.resname for site in rep.ligands})
    chosen = o.ligand or (types[0] if len(types) == 1 else None)
    if len(types) > 1 and not o.ligand:
        raise Refused(f"Several ligand types present ({', '.join(types)}). Specify one with --ligand.")
    sites = [site for site in rep.ligands if site.resname == chosen] if chosen else []
    log.add(
        "Inspection",
        "Structure",
        [
            ("Protein chains", len(rep.protein_chains)),
            ("Ligands in entry", len(rep.ligands)),
            ("Crystallographic waters", f"{rep.waters} (removed)"),
            ("Ligand simulated", chosen or "none"),
            ("Ligand copies simulated", len(sites)),
        ],
    )
    protein.extract_protein(st, o.chains, work / "protein_raw.pdb", log)
    protein.protonate(work / "protein_raw.pdb", work / "protein_h.pdb", o.ph, log)
    protein.cap_and_split(work / "protein_h.pdb", rep, work / "protein_capped.pdb", log)
    if sites:
        smiles = o.ligand_smiles or ligand.chem_comp_smiles(chosen, work)
        ligand.prepare_ligands(st, sites, smiles, work, log)
    if o.membrane:
        info = membrane.orient(work, log)
        L, W = membrane.bilayer_spec(info)
        bil = membrane.get_bilayer(L, W, o.cache_dir or work.parent / "_bilayer_cache", log)
        membrane.insert(work, bil, log)
        membrane.assemble(work, bool(sites), log)
    else:
        build.build_soluble(work, bool(sites), o.buffer, o.salt, log)
    gromacs.convert(work, log)
    gromacs.add_restraints(work, log)
    gromacs.write_protocol(work, o.membrane, o.prod_ns, o.temperature, log)
    (work / "CHANGELOG.md").write_text(log.to_markdown())
    return log
