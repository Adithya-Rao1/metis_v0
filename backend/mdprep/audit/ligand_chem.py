"""RDKit checks on ligand graphs: hydrogen counts from valence and bond orders left open by coordinates."""

from __future__ import annotations

from rdkit import Chem
from rdkit.Chem import rdDetermineBonds

from backend.mdprep.audit.ligand_structure import StructureLigand
from backend.mdprep.audit.ligand_topology import Topology

PERIODIC_TABLE = Chem.GetPeriodicTable()
BOND_TYPES = {
    "1": Chem.BondType.SINGLE,
    "am": Chem.BondType.SINGLE,
    "2": Chem.BondType.DOUBLE,
    "3": Chem.BondType.TRIPLE,
    "ar": Chem.BondType.AROMATIC,
}
SINGLE_BOND_SLACK_A = 0.03
CHALCOGENS = {8, 16}


def _atomic_number(element: str) -> int:
    return PERIODIC_TABLE.GetAtomicNumber(element)


def topology_mol(topology: Topology) -> Chem.Mol | None:
    if any(b.order not in BOND_TYPES for b in topology.bonds):
        return None
    mol = Chem.RWMol()
    for atom in topology.atoms:
        new = Chem.Atom(_atomic_number(atom.element))
        new.SetNoImplicit(False)
        mol.AddAtom(new)
    for bond in topology.bonds:
        mol.AddBond(bond.first, bond.second, BOND_TYPES[str(bond.order)])
    try:
        Chem.SanitizeMol(mol, Chem.SANITIZE_ALL ^ Chem.SANITIZE_PROPERTIES)
    except Chem.rdchem.MolSanitizeException:
        return None
    mol.UpdatePropertyCache(strict=False)
    return mol


def _unsatisfied_valences(mol: Chem.Mol) -> int:
    """Open valences left after pairing each terminal O or S with an open neighbor (resonance-form double bond)."""
    open_valences = {a.GetIdx(): a.GetNumImplicitHs() for a in mol.GetAtoms()}
    for atom in mol.GetAtoms():
        if atom.GetAtomicNum() not in CHALCOGENS or atom.GetDegree() != 1:
            continue
        i, j = atom.GetIdx(), atom.GetNeighbors()[0].GetIdx()
        if open_valences[i] > 0 and open_valences[j] > 0:
            open_valences[i] -= 1
            open_valences[j] -= 1
    return sum(open_valences.values())


def hydrogen_counts(topology: Topology) -> tuple[int, int] | None:
    """(expected, found) hydrogens; charged groups are allowed one fewer or extra hydrogen per unit charge."""
    mol = topology_mol(topology)
    if mol is None:
        return None
    found = sum(1 for a in mol.GetAtoms() if a.GetAtomicNum() == 1)
    deficit = _unsatisfied_valences(mol)
    cations = sum(1 for a in mol.GetAtoms() if a.GetAtomicNum() == 7 and a.GetTotalValence() > 3)
    allowed = max(0, -round(topology.net_charge)) + cations
    missing = max(0, deficit - allowed)
    return found + missing, found


def _structure_mol(ligand: StructureLigand) -> Chem.RWMol:
    mol = Chem.RWMol()
    conf = Chem.Conformer(len(ligand.atoms))
    for i, atom in enumerate(ligand.atoms):
        mol.AddAtom(Chem.Atom(_atomic_number(atom.element)))
        conf.SetAtomPosition(i, atom.position)
    mol.AddConformer(conf)
    rdDetermineBonds.DetermineConnectivity(mol)
    return mol


def _orders_resolved(mol: Chem.RWMol, net_charge: int) -> bool:
    try:
        rdDetermineBonds.DetermineBondOrders(mol, charge=net_charge)
    except ValueError:
        return False
    return True


def _open_bonds(mol: Chem.RWMol, ligand: StructureLigand) -> list[tuple[str, str]]:
    """Bonds shorter than a single bond between two atoms that still have free valence."""
    free = {
        a.GetIdx(): PERIODIC_TABLE.GetDefaultValence(a.GetAtomicNum()) - a.GetDegree() for a in mol.GetAtoms()
    }
    conf = mol.GetConformer()
    pairs = []
    for bond in mol.GetBonds():
        i, j = bond.GetBeginAtomIdx(), bond.GetEndAtomIdx()
        single = sum(PERIODIC_TABLE.GetRcovalent(mol.GetAtomWithIdx(k).GetAtomicNum()) for k in (i, j))
        length = (conf.GetAtomPosition(i) - conf.GetAtomPosition(j)).Length()
        if free[i] > 0 and free[j] > 0 and length < single + SINGLE_BOND_SLACK_A:
            pairs.append((ligand.atoms[i].name, ligand.atoms[j].name))
    return pairs


def ambiguous_bonds(ligand: StructureLigand, net_charge: int = 0) -> list[tuple[str, str]]:
    mol = _structure_mol(ligand)
    if ligand.has_hydrogens and _orders_resolved(mol, net_charge):
        return []
    return _open_bonds(mol, ligand)
