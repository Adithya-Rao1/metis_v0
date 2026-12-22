"""Orchestrator: inspect -> protein -> ligand -> assemble -> GROMACS bundle -> README with the change log."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

from . import adv_prep, build, exports, fetch, gromacs, ligand, membrane, protein
from .advanced import AdvancedSpec
from .audit.schema import AuditReport
from .changelog import ChangeLog
from .forcefields import DEFAULT_LIGAND, DEFAULT_PROTEIN, DEFAULT_WATER, resolve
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
    protein_ff: str = DEFAULT_PROTEIN
    water_model: str = DEFAULT_WATER
    ligand_ff: str = DEFAULT_LIGAND
    cache_dir: Path | None = None  # bilayer cache (membrane mode)
    advanced: AdvancedSpec | None = None  # None: the standard flow, unchanged
    audit: AuditReport | None = None  # the stored audit of this input, when one was run
    audit_stale: bool = False  # an audit exists but was computed for another input or pH
    extra: dict = field(default_factory=dict)


class Refused(Exception):
    """The entry contains something the tool will not guess at; the message says what and why."""


def _record_audit(log: ChangeLog, o: Options) -> None:
    if o.audit is None:
        log.audit("stale" if o.audit_stale else "not_run", {})
        return
    for f in o.audit.faults:
        if f.decision:
            log.decision(f.code, f.decision, f.metrics, f.id)
    counts = o.audit.counts
    log.audit("overridden" if counts.undecided else "reviewed", counts.model_dump())


def _record_forcefield(log: ChangeLog, ff) -> None:
    rows = [
        ("Protein", ff.protein.label),
        ("Water", f"{ff.water.label} ({ff.water.sites}-site)"),
        ("Ligand", ff.ligand.label),
        ("Protein set developed with water", "yes" if ff.paired else "no"),
    ]
    (log.add if ff.paired else log.warn)("System", "Force field", rows)


def prepare(o: Options) -> ChangeLog:
    log = ChangeLog()
    try:
        ff = resolve(o.protein_ff, o.water_model, o.ligand_ff)
    except ValueError as e:
        raise Refused(str(e)) from None
    if o.membrane and (ff.protein.id, ff.water.id, ff.ligand.id) != (DEFAULT_PROTEIN, DEFAULT_WATER, DEFAULT_LIGAND):
        raise Refused("Membrane systems use ff14SB, TIP3P and GAFF2 (Lipid21) for now.")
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
    _record_audit(log, o)
    _record_forcefield(log, ff)
    spec = o.advanced
    protein.extract_protein(st, o.chains, work / "protein_raw.pdb", log)
    truncated, bonds = protein.resolve_termini(rep, o.audit, o.chains, log), []
    if spec is not None:
        if spec.mutations:
            adv_prep.apply_mutations(work / "protein_raw.pdb", work / "protein_raw.pdb", spec.mutations, log)
        protein.protonate(work / "protein_raw.pdb", work / "protein_h.pdb", o.ph, log)
        adv_prep.apply_protonation(work / "protein_h.pdb", work / "protein_h.pdb", spec.protonation, log)
        pairs, far = adv_prep.plan_disulfides(work / "protein_h.pdb", work / "protein_h.pdb", spec.disulfides, log)
        if spec.termini:
            truncated = adv_prep.termini_overrides(spec, truncated, log)
    else:
        protein.protonate(work / "protein_raw.pdb", work / "protein_h.pdb", o.ph, log)
    protein.cap_and_split(work / "protein_h.pdb", work / "protein_capped.pdb", log, truncated, o.audit)
    if spec is not None and far:
        import json

        bonds = adv_prep.bond_commands(far, json.loads((work / "residue_map.json").read_text()))
    if spec is not None and (spec.water.mode != "none" or spec.ions):
        adv_prep.extras(st, sites, spec, o.chains, work / "extras.pdb", log)
    if sites:
        smiles = o.ligand_smiles or ligand.chem_comp_smiles(chosen, work)
        ligand.prepare_ligands(st, sites, smiles, work, log, ff.ligand)
    if o.membrane:
        info = membrane.orient(work, log)
        L, W = membrane.bilayer_spec(info)
        bil = membrane.get_bilayer(L, W, o.cache_dir or work.parent / "_bilayer_cache", log)
        membrane.insert(work, bil, log)
        membrane.assemble(work, bool(sites), log)
    else:
        build.build_soluble(work, bool(sites), o.buffer, o.salt, log, bonds, ff)
    build.relax_hydrogens(work, log)
    gromacs.convert(work, log)
    proto = spec.protocol if spec is not None else None
    gromacs.add_restraints(work, log, proto.restraints.selection if proto else "heavy")
    gromacs.write_protocol(work, o.membrane, o.prod_ns, o.temperature, log, proto)
    temp = proto.temperature if proto and proto.temperature is not None else o.temperature
    ns = proto.prod.ns if proto and proto.prod.ns is not None else o.prod_ns
    exports.write_amber(work, temp, ns, log)
    exports.write_openmm(work, temp, ns, log)
    if spec is not None:
        (work / "recipe.json").write_text(spec.model_dump_json(indent=1))
    (work / "CHANGELOG.md").write_text(log.to_markdown())
    return log
