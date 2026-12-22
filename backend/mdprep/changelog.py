"""Change log: every choice the tool makes is recorded as a step with labelled values, so it can be reviewed and overridden."""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field

Items = Sequence[tuple[str, object]]  # values are shown with str(); numbers are accepted


@dataclass
class Entry:
    step: str
    title: str
    items: list[tuple[str, str]]
    level: str = "info"  # info | warning
    data: dict = field(default_factory=dict)  # structured payload for replay; empty for ordinary steps


@dataclass
class ChangeLog:
    entries: list[Entry] = field(default_factory=list)

    def add(self, step: str, title: str, items: Items, level: str = "info") -> None:
        self.entries.append(Entry(step, title, [(k, str(v)) for k, v in items], level))

    def warn(self, step: str, title: str, items: Items) -> None:
        self.add(step, title, items, "warning")

    def decision(
        self, code: str, option: str, metrics: Mapping[str, object], fault_id: str | None = None
    ) -> None:
        """A user decision, or the default the builder applied (option "default_cap") with no decision on record."""
        data: dict = {"code": code, "option": option, "metrics": dict(metrics)}
        if fault_id is not None:
            data["fault_id"] = fault_id
        items = [(k, data[k]) for k in ("fault_id", "code", "option") if k in data]
        self.add("Decision", code, [*items, *((f"metric.{k}", v) for k, v in metrics.items())])
        self.entries[-1].data = data

    def audit(self, status: str, counts: Mapping[str, int]) -> None:
        """status: not_run | stale | reviewed | overridden."""
        self.add("Audit", status, list(counts.items()))
        self.entries[-1].data = {"audit": status, **counts}

    @property
    def warnings(self) -> list[Entry]:
        return [e for e in self.entries if e.level == "warning"]

    def to_markdown(self) -> str:
        out = ["# Change log", ""]
        for e in self.entries:
            out.append(f"## {e.step} | {e.title}" + (" [WARNING]" if e.level == "warning" else ""))
            out += [f"- {k}: {v}" for k, v in e.items]
            out.append("")
        return "\n".join(out)


LEGACY_STEPS = {
    "inspect": "Inspection",
    "protein": "Protein",
    "ligand": "Ligand",
    "system": "System",
    "gromacs": "GROMACS",
    "protocol": "Protocol",
    "membrane": "Membrane",
}


def parse_markdown(text: str) -> list[dict]:
    """Read a CHANGELOG.md back into entries. Runs written before the step-box format (a Step/What/Action table) are converted."""
    entries: list[dict] = []
    cur: dict | None = None
    for ln in text.splitlines():
        m = re.match(r"^## (.+?) \| (.+?)( \[WARNING\])?$", ln)
        if m:
            cur = {
                "step": m.group(1),
                "title": m.group(2),
                "items": [],
                "level": "warning" if m.group(3) else "info",
            }
            entries.append(cur)
        elif cur is not None and ln.startswith("- ") and ": " in ln:
            k, v = ln[2:].split(": ", 1)
            cur["items"].append([k, v])
        elif ln.startswith("|") and not ln.startswith("| Step") and not ln.startswith("|---"):
            c = [x.strip() for x in ln.strip().strip("|").split("|")]
            if len(c) >= 3:
                warn = c[1].startswith("WARNING: ")
                entries.append(
                    dict(
                        step=LEGACY_STEPS.get(c[0], c[0].capitalize()),
                        title=c[1][9:] if warn else c[1],
                        items=[["Action", "|".join(c[2:])]],
                        level="warning" if warn else "info",
                    )
                )
    return entries
