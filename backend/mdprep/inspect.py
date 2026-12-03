"""Read an mmCIF/PDB entry and say, in plain terms, what is in it and what the tool will and will not do with it.

The inspector never edits anything. `prepare` runs it first and refuses (with a reason a chemist can act on) when the
entry contains something a generic pipeline cannot handle safely: metals, covalent ligands, unknown residues."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

import gemmi

WATER = {"HOH", "DOD", "WAT"}
IONS = {"NA", "K", "CL", "BR", "I", "LI", "RB", "CS", "F"}  # monatomic, handled by the force field's ion set
METALS = {
    "ZN",
    "FE",
    "FE2",
    "CU",
    "CU1",
    "MN",
    "CO",
    "NI",
    "MG",
    "CA",
    "CD",
    "HG",
    "MO",
    "W",
    "PT",
    "AU",
    "AG",
}
# crystallisation/purification additives that are not the ligand of interest
ADDITIVES = {
    "GOL",
    "EDO",
    "PEG",
    "PGE",
    "PG4",
    "SO4",
    "PO4",
    "ACT",
    "DMS",
    "TRS",
    "MPD",
    "BME",
    "FMT",
    "NAG_X",
}
SUGARS = {
    "NAG",
    "NDG",
    "A2G",
    "BMA",
    "MAN",
    "FUC",
    "FUL",
    "GAL",
    "GLA",
    "BGC",
    "GLC",
    "SIA",
    "XYS",
    "NGA",
    "RIB",
}
SELENO = {"MSE": "MET"}  # modified residues with an exact standard parent we convert automatically


@dataclass
class LigandSite:
    resname: str
    chain: str
    seqid: int
    heavy_atoms: int
    covalent_to_protein: bool


@dataclass
class Report:
    pdb_id: str
    title: str
    method: str
    resolution: float | None
    protein_chains: dict[str, tuple[int, int, int]] = field(
        default_factory=dict
    )  # chain -> (first, last, n_residues)
    gaps: dict[str, list[tuple[int, int]]] = field(
        default_factory=dict
    )  # chain -> missing runs inside the modeled range
    truncated: dict[str, tuple[bool, bool]] = field(
        default_factory=dict
    )  # chain -> (N-term truncated, C-term truncated)
    ligands: list[LigandSite] = field(default_factory=list)
    additives: dict[str, int] = field(default_factory=dict)
    metals: dict[str, int] = field(default_factory=dict)
    ions: dict[str, int] = field(default_factory=dict)
    waters: int = 0
    glycans: dict[str, int] = field(default_factory=dict)  # sugar residues covalently attached to the protein
    disulfides: list[tuple[str, int, str, int]] = field(default_factory=list)
    modified: dict[str, int] = field(default_factory=dict)  # modified residue name -> count
    blockers: list[tuple[str, str]] = field(default_factory=list)  # (label, reason)
    notes: list[tuple[str, str]] = field(default_factory=list)  # (label, handling)

    @property
    def ok(self) -> bool:
        return not self.blockers

    def sections(self) -> list[dict]:
        """Inspection result as labelled boxes: [{title, items: [[label, value], ...], level}]"""
        fmt = lambda d: ", ".join(f"{k} \u00d7{v}" for k, v in d.items())
        runs = lambda g: ", ".join(f"{a}-{b}" for a, b in g)
        head = [("PDB ID", self.pdb_id), ("Title", self.title), ("Method", self.method)]
        if self.resolution:
            head.append(("Resolution", f"{self.resolution:.2f} \u00c5"))
        chains = []
        for ch, (a, b, n) in self.protein_chains.items():
            t = self.truncated.get(ch, (False, False))
            parts = [f"residues {a}-{b}", f"{n} modeled"]
            if t[0]:
                parts.append("N-terminus truncated")
            if t[1]:
                parts.append("C-terminus truncated")
            if self.gaps.get(ch):
                parts.append(f"missing {runs(self.gaps[ch])}")
            chains.append((f"Chain {ch}", "; ".join(parts)))
        mols = [
            (
                "Ligand",
                f"{l.resname} (chain {l.chain}, residue {l.seqid}, {l.heavy_atoms} heavy atoms)"
                + ("; covalently bound" if l.covalent_to_protein else ""),
            )
            for l in self.ligands
        ] or [("Ligand", "none detected")]
        for name, d in (
            ("Crystallization additives (ignored)", self.additives),
            ("Metal ions", self.metals),
            ("Monatomic ions", self.ions),
            ("Glycans on protein", self.glycans),
            ("Modified residues", self.modified),
        ):
            if d:
                mols.append((name, fmt(d)))
        mols.append(("Crystallographic waters", self.waters))
        if self.disulfides:
            mols.append(("Disulfide bonds", len(self.disulfides)))
        out = [
            dict(title="Structure", items=[list(x) for x in head], level="info"),
            dict(title="Protein chains", items=[list(x) for x in chains], level="info"),
            dict(title="Small molecules", items=[list(x) for x in mols], level="info"),
        ]
        if self.notes:
            out.append(dict(title="Preparation handling", items=[list(x) for x in self.notes], level="info"))
        if self.blockers:
            out.append(
                dict(
                    title="Automatic preparation blocked",
                    items=[list(x) for x in self.blockers],
                    level="warning",
                )
            )
        return out

    def to_markdown(self) -> str:
        out = [f"# Structure inspection: {self.pdb_id}", ""]
        for sec in self.sections():
            out.append(f"## {sec['title']}" + (" [WARNING]" if sec["level"] == "warning" else ""))
            out += [f"- {k}: {v}" for k, v in sec["items"]]
            out.append("")
        return "\n".join(out)


def load(path: str | Path) -> gemmi.Structure:
    p = Path(path)
    st = gemmi.read_structure(str(p))
    st.setup_entities()
    st.remove_hydrogens()
    st.remove_alternative_conformations()
    return st


def inspect(st: gemmi.Structure, pdb_id: str = "", strip_glycans: bool = False) -> Report:
    model = st[0]
    info = st.info
    res = st.resolution or None

    def meta(key, default=""):
        try:
            return info[key].strip('"')
        except (KeyError, TypeError):
            return default

    rep = Report(pdb_id or st.name, meta("_struct.title"), meta("_exptl.method", "unknown"), res)
    seq_of = {}  # (chain label asym) -> entity polymer sequence length
    for ent in st.entities:
        if ent.entity_type == gemmi.EntityType.Polymer:
            for sub in ent.subchains:
                seq_of[sub] = len(ent.full_sequence)
    protein_atoms = []
    for ch in model:
        poly = ch.get_polymer()
        if len(poly) and poly.check_polymer_type() in (gemmi.PolymerType.PeptideL,):
            first, last = poly[0].seqid.num, poly[len(poly) - 1].seqid.num
            rep.protein_chains[ch.name] = (first, last, len(poly))
            ent = st.get_entity_of(poly)
            total = len(ent.full_sequence) if ent else last
            rep.truncated[ch.name] = (first > 1, last < total)
            runs = []
            prev = None
            for r in poly:
                if prev is not None and r.seqid.num - prev.seqid.num > 1:
                    runs.append((prev.seqid.num + 1, r.seqid.num - 1))
                prev = r
            if runs:
                rep.gaps[ch.name] = runs
            for r in poly:
                if r.name in SELENO:
                    rep.modified[r.name] = rep.modified.get(r.name, 0) + 1
                elif (
                    gemmi.find_tabulated_residue(r.name) is None
                    or not gemmi.find_tabulated_residue(r.name).is_amino_acid()
                ):
                    rep.blockers.append(
                        (
                            "Unknown residue",
                            f"{r.name} {r.seqid.num} (chain {ch.name}) is not parameterized by standard protein force fields",
                        )
                    )
                for a in r:
                    protein_atoms.append((a.pos, ch.name, r))
    ns = gemmi.NeighborSearch(model, st.cell, 5).populate()
    cs = gemmi.ContactSearch(2.3)
    for ch in model:
        for r in ch:
            if r.het_flag != "H":
                continue
            if r.name in WATER:
                rep.waters += 1
                continue
            heavy = len(r)
            if heavy == 1 and r.name.upper() in IONS:
                rep.ions[r.name] = rep.ions.get(r.name, 0) + 1
            elif r.name.upper() in METALS:
                rep.metals[r.name] = rep.metals.get(r.name, 0) + 1
            elif r.name in ADDITIVES:
                rep.additives[r.name] = rep.additives.get(r.name, 0) + 1
            elif heavy >= 5:
                rep.ligands.append(LigandSite(r.name, ch.name, r.seqid.num, heavy, False))
            else:
                rep.additives[r.name] = rep.additives.get(r.name, 0) + 1
    # covalent links from the file's own struct_conn records and from geometry
    covalent = set()
    for con in st.connections:
        if con.type == gemmi.ConnectionType.Covale:
            covalent.add((con.partner1.chain_name, con.partner1.res_id.seqid.num))
            covalent.add((con.partner2.chain_name, con.partner2.res_id.seqid.num))
        if con.type == gemmi.ConnectionType.Disulf:
            rep.disulfides.append(
                (
                    con.partner1.chain_name,
                    con.partner1.res_id.seqid.num,
                    con.partner2.chain_name,
                    con.partner2.res_id.seqid.num,
                )
            )
    for l in rep.ligands:
        if (l.chain, l.seqid) in covalent:
            l.covalent_to_protein = True
    for l in [l for l in rep.ligands if l.covalent_to_protein and l.resname in SUGARS]:
        rep.glycans[l.resname] = rep.glycans.get(l.resname, 0) + 1
        rep.ligands.remove(l)
    if rep.glycans:
        if strip_glycans:
            rep.notes.append(
                (
                    "Glycans",
                    "removed (strip glycans selected); simulated protein lacks its sugars, which can alter surface behavior near glycosylation sites",
                )
            )
        else:
            rep.blockers.append(
                (
                    "Glycosylated protein",
                    "("
                    + ", ".join(rep.glycans)
                    + ") glycans require a dedicated force field (GLYCAM) and are not modeled; "
                    "'strip glycans' simulates the bare protein, with sugar proximity to the site of interest to be verified",
                )
            )
    for l in rep.ligands:
        if l.covalent_to_protein:
            rep.blockers.append(
                (
                    "Covalent ligand",
                    f"{l.resname} (chain {l.chain}) is covalently bound; a covalent inhibitor requires custom bonded "
                    "parameterization, which is not generated",
                )
            )
    if rep.metals:
        rep.blockers.append(
            (
                "Metal ions",
                "("
                + ", ".join(rep.metals)
                + ") metal-binding sites require dedicated parameters (bonded or nonbonded models) "
                "and a protonation choice, which are not assigned",
            )
        )
    if not rep.protein_chains:
        rep.blockers.append(("Protein", "no chain found"))
    if any(g for g in rep.gaps.values()):
        rep.notes.append(
            ("Chain breaks", "capped with ACE/NME; both pieces stay uncharged; missing residues not modeled")
        )
    if any(t[0] or t[1] for t in rep.truncated.values()):
        rep.notes.append(("Truncated termini", "capped with ACE/NME, not charged"))
    if rep.disulfides:
        rep.notes.append(("Disulfide-bonded cysteines", "treated as cystine (CYX)"))
    if len(rep.ligands) > 1:
        names = {l.resname for l in rep.ligands}
        rep.notes.append(
            (
                "Ligand copies",
                f"{len(rep.ligands)} of {len(names)} chemical type(s) ({', '.join(sorted(names))}); one parameter set per type",
            )
        )
    return rep
