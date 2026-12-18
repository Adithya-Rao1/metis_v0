"""Advanced mode: the typed spec a user may send on top of the standard preparation, and the checks that keep it inside the
service's limits. Nothing here runs a program or touches a file. Every value is an enum, a bounded number or a residue id; text
never reaches a shell, a path or an MDP line unchecked (see `check_mdp_overrides`).

Everything is optional. A missing field means the standard behaviour, so `AdvancedSpec()` changes nothing."""

from __future__ import annotations

import os
import re
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

CHAIN = Annotated[str, Field(pattern=r"^[A-Za-z0-9]{1,4}$")]
RESNUM = Annotated[int, Field(ge=-999, le=9999)]

STANDARD_STEP_PS = 0.002  # equilibration always uses 2 fs
MAX_EQUIL_STAGES = 8
MAX_EQUIL_NS = 50.0
MAX_PROD_NS = 2000.0  # same as PrepareReq.prod_ns
MAX_FRAMES = 100_000  # frames in the production trajectory
MAX_TRAJECTORY_BYTES = 3 * 1024**3  # estimated xtc size; one job folder may hold 4 GiB in total (limits.MAX_JOB_BYTES)
MAX_MUTATIONS = 5
MAX_PROTONATION = 200

# State names that are legal for each residue type (Amber names). Anything else is refused.
LEGAL_STATES: dict[str, set[str]] = {
    "HIS": {"HID", "HIE", "HIP"},
    "HID": {"HID", "HIE", "HIP"},
    "HIE": {"HID", "HIE", "HIP"},
    "HIP": {"HID", "HIE", "HIP"},
    "ASP": {"ASP", "ASH"},
    "ASH": {"ASP", "ASH"},
    "GLU": {"GLU", "GLH"},
    "GLH": {"GLU", "GLH"},
    "LYS": {"LYS", "LYN"},
    "LYN": {"LYS", "LYN"},
    "CYS": {"CYS", "CYM", "CYX"},
    "CYM": {"CYS", "CYM", "CYX"},
    "CYX": {"CYS", "CYM", "CYX"},
}
ALL_STATES = sorted({s for v in LEGAL_STATES.values() for s in v})
MUTATION_TARGETS = ["ALA", "ARG", "ASN", "ASP", "GLN", "GLU", "GLY", "HIS", "ILE", "LEU", "LYS", "MET", "PHE", "SER", "THR", "TRP", "TYR", "VAL"]
KEEP_IONS = ["ZN", "MG", "CA", "NA", "K", "CL", "MN"]

# MDP keys a user may override: key -> ("int"|"float", low, high) or ("enum", {values}). Keys are compared case-insensitively
# with "_" read as "-". Anything not listed is refused, which excludes `include`, `define`, `tinit`, `nsteps`, file names, etc.
MDP_ALLOWED: dict[str, tuple] = {
    "nstcalcenergy": ("int", 1, 1000),
    "nstcomm": ("int", 1, 1000),
    "comm-mode": ("enum", {"linear", "angular", "none"}),
    "nsttcouple": ("int", -1, 100),
    "nstpcouple": ("int", -1, 100),
    "dispcorr": ("enum", {"no", "enerpres", "ener"}),
    "rvdw": ("float", 0.95, 1.4),
    "rcoulomb": ("float", 0.95, 1.4),
    "fourierspacing": ("float", 0.08, 0.2),
    "pme-order": ("int", 4, 6),
    "ewald-rtol": ("float", 1e-6, 1e-3),
    "lincs-order": ("int", 1, 8),
    "lincs-iter": ("int", 1, 4),
    "constraints": ("enum", {"h-bonds", "all-bonds"}),
}
_VALUE = re.compile(r"^[A-Za-z0-9.+\-]{1,24}$")


class _M(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ResRef(_M):
    chain: CHAIN
    resnum: RESNUM


class Protonation(_M):
    chain: CHAIN
    resnum: RESNUM
    state: Literal[tuple(ALL_STATES)]  # type: ignore[valid-type]


class Disulfides(_M):
    mode: Literal["auto", "none", "explicit"] = "auto"
    pairs: list[Annotated[list[ResRef], Field(min_length=2, max_length=2)]] = Field(default_factory=list, max_length=40)

    @model_validator(mode="after")
    def _pairs_only_when_explicit(self):
        if self.mode != "explicit" and self.pairs:
            raise ValueError("pairs are only used with mode 'explicit'")
        if self.mode == "explicit" and not self.pairs:
            raise ValueError("mode 'explicit' needs at least one pair")
        return self


class Water(_M):
    mode: Literal["none", "near_ligand", "all"] = "none"
    radius_A: float = Field(default=5.0, ge=2.0, le=12.0)


class Terminus(_M):
    chain: CHAIN
    n: Literal["auto", "charged", "cap"] = "auto"
    c: Literal["auto", "charged", "cap"] = "auto"


class Mutation(_M):
    chain: CHAIN
    resnum: RESNUM
    to: Literal[tuple(MUTATION_TARGETS)]  # type: ignore[valid-type]


# --------------------------------------------------------------------------------------------------------- protocol
class EM(_M):
    steps: int = Field(default=10000, ge=100, le=50000)
    emtol: float = Field(default=500.0, ge=10.0, le=5000.0)
    restraint_fc: int = Field(default=1000, ge=0, le=5000)


class EquilStage(_M):
    ns: float = Field(gt=0, le=20.0)
    ensemble: Literal["NVT", "NPT"] = "NPT"
    restraint_fc: int = Field(default=0, ge=0, le=5000)


class Prod(_M):
    ns: float | None = Field(default=None, gt=0, le=MAX_PROD_NS)  # None: the request's prod_ns
    dt_fs: Literal[1, 2] = 2
    restraint_fc: int = Field(default=0, ge=0, le=1000)


class Thermostat(_M):
    type: Literal["v-rescale", "nose-hoover"] = "v-rescale"
    tau_t_ps: float = Field(default=1.0, ge=0.1, le=10.0)

    @model_validator(mode="after")
    def _nose_hoover_needs_a_slow_coupling(self):
        if self.type == "nose-hoover" and self.tau_t_ps < 0.5:
            raise ValueError("nose-hoover needs tau_t_ps of at least 0.5")
        return self


class Barostat(_M):
    type: Literal["c-rescale", "parrinello-rahman"] = "c-rescale"  # applies to production; equilibration always uses C-rescale
    tau_p_ps: float = Field(default=5.0, ge=1.0, le=20.0)
    pressure_bar: float = Field(default=1.0, ge=0.5, le=10.0)


class Restraints(_M):
    selection: Literal["heavy", "backbone", "ligand_heavy", "none"] = "heavy"


class Output(_M):
    xtc_every_ps: float = Field(default=50.0, ge=1.0, le=1000.0)  # production trajectory
    energy_every_ps: float = Field(default=2.0, ge=0.2, le=100.0)


class Protocol(_M):
    em: EM = Field(default_factory=EM)
    equil: list[EquilStage] | None = Field(default=None, min_length=1, max_length=MAX_EQUIL_STAGES)  # None: the standard five
    prod: Prod = Field(default_factory=Prod)
    thermostat: Thermostat = Field(default_factory=Thermostat)
    barostat: Barostat = Field(default_factory=Barostat)
    restraints: Restraints = Field(default_factory=Restraints)
    output: Output = Field(default_factory=Output)
    temperature: float | None = Field(default=None, ge=250, le=400)  # None: the request's temperature
    seed: int = Field(default=20260101, ge=1, le=2**31 - 1)
    mdp_overrides: dict[Annotated[str, Field(max_length=40)], Annotated[str, Field(max_length=24)]] = Field(
        default_factory=dict, max_length=20
    )

    @model_validator(mode="after")
    def _limits(self):
        if self.equil is not None and sum(s.ns for s in self.equil) > MAX_EQUIL_NS:
            raise ValueError(f"equilibration is limited to {MAX_EQUIL_NS:g} ns in total")
        check_mdp_overrides(self.mdp_overrides)
        o = {k.lower().replace("_", "-"): v for k, v in self.mdp_overrides.items()}
        if "rvdw" in o and "rcoulomb" in o and float(o["rvdw"]) != float(o["rcoulomb"]):
            raise ValueError("rvdw and rcoulomb must be equal")
        return self


class AdvancedSpec(_M):
    protonation: list[Protonation] = Field(default_factory=list, max_length=MAX_PROTONATION)
    disulfides: Disulfides = Field(default_factory=Disulfides)
    water: Water = Field(default_factory=Water)
    ions: list[Literal[tuple(KEEP_IONS)]] = Field(default_factory=list, max_length=len(KEEP_IONS))  # type: ignore[valid-type]
    termini: list[Terminus] = Field(default_factory=list, max_length=50)
    mutations: list[Mutation] = Field(default_factory=list, max_length=MAX_MUTATIONS)
    protocol: Protocol = Field(default_factory=Protocol)

    @model_validator(mode="after")
    def _no_duplicates(self):
        seen = set()
        for p in self.protonation:
            k = (p.chain, p.resnum)
            if k in seen:
                raise ValueError(f"residue {p.chain}{p.resnum} appears twice in protonation")
            seen.add(k)
        seen = set()
        for m in self.mutations:
            k = (m.chain, m.resnum)
            if k in seen:
                raise ValueError(f"residue {m.chain}{m.resnum} is mutated twice")
            seen.add(k)
        if len(set(self.ions)) != len(self.ions):
            raise ValueError("ions are listed twice")
        chains = [t.chain for t in self.termini]
        if len(set(chains)) != len(chains):
            raise ValueError("a chain appears twice in termini")
        return self


# ------------------------------------------------------------------------------------------------------------- checks
def normalise_key(key: str) -> str:
    return key.strip().lower().replace("_", "-")


def check_mdp_overrides(over: dict[str, str]) -> None:
    """Every key must be on the allow-list and every value typed and in range. Raises ValueError with the reason."""
    for key, val in over.items():
        k = normalise_key(key)
        rule = MDP_ALLOWED.get(k)
        if rule is None:
            raise ValueError(f"mdp key '{key}' is not allowed")
        if not isinstance(val, str) or not _VALUE.match(val):
            raise ValueError(f"mdp value for '{key}' is not valid")
        if rule[0] == "enum":
            if val.lower() not in rule[1]:
                raise ValueError(f"mdp value for '{key}' must be one of {sorted(rule[1])}")
            continue
        try:
            x = int(val) if rule[0] == "int" else float(val)
        except ValueError:
            raise ValueError(f"mdp value for '{key}' must be a number") from None
        if not (rule[1] <= x <= rule[2]):
            raise ValueError(f"mdp value for '{key}' must be between {rule[1]} and {rule[2]}")


def apply_mdp_overrides(text: str, over: dict[str, str]) -> str:
    """Replace the value of each overridden key in a generated MDP, or append it when the file does not set it."""
    if not over:
        return text
    check_mdp_overrides(over)
    want = {normalise_key(k): (k, v) for k, v in over.items()}
    out, done = [], set()
    for line in text.splitlines():
        key = line.split("=", 1)[0].strip() if "=" in line and not line.lstrip().startswith(";") else None
        nk = normalise_key(key) if key else None
        if nk in want:
            out.append(f"{want[nk][0].replace('_', '-')} = {want[nk][1]}")
            done.add(nk)
        else:
            out.append(line)
    for nk, (k, v) in want.items():
        if nk not in done:
            out.append(f"{k.replace('_', '-')} = {v}")
    return "\n".join(out) + "\n"


def n_frames(prod_ns: float, xtc_every_ps: float) -> int:
    return int(prod_ns * 1000 / xtc_every_ps)


def check_output_volume(prod_ns: float, xtc_every_ps: float) -> None:
    """Refuse a request whose production trajectory could not fit a job folder. Before atoms are known: frame count only."""
    if n_frames(prod_ns, xtc_every_ps) > MAX_FRAMES:
        raise ValueError(
            f"{n_frames(prod_ns, xtc_every_ps)} trajectory frames is over the limit of {MAX_FRAMES}; save less often"
        )


def estimate_trajectory_bytes(atoms: int, frames: int) -> int:
    """Rough xtc size: about 1.3 bytes per coordinate at the default precision, three coordinates per atom."""
    return int(atoms * 3 * 1.3 * frames)


def enabled() -> bool:
    """METIS_ENABLE_MD_ADVANCED, default off. Read at call time so a test or an operator can flip it without a restart."""
    return os.environ.get("METIS_ENABLE_MD_ADVANCED", "").strip().lower() in {"1", "true", "yes", "on"}


def spec_from_json(data: dict | None) -> AdvancedSpec | None:
    """Worker side: rebuild the spec from meta.json params (already validated by the API; validated again here)."""
    return AdvancedSpec.model_validate(data) if data else None
