"""Pareto fronts over model predictions and user-supplied properties, with and without intervals.

Objectives are put in minimize form as (optimistic, point, pessimistic). The interval-aware front lets A take
its pessimistic value and B its optimistic one, so a compound drops only when the gap exceeds the error bars.
"""

from __future__ import annotations

import math
import uuid
from typing import Annotated, Literal

import numpy as np
from pydantic import BaseModel, Field, StringConstraints, model_validator

from backend.ranking.engine import RankingError, point_value
from backend.schemas.contracts import Prediction, Strict

MAX_OBJECTIVES = 10
Name = Annotated[str, StringConstraints(pattern=r"^[^\x00-\x1f\x7f]{1,64}$")]
Finite = Annotated[float, Field(allow_inf_nan=False)]


class CustomValue(Strict):
    value: Finite
    low: Finite | None = None
    high: Finite | None = None

    @model_validator(mode="after")
    def _ordered(self):
        lo = self.value if self.low is None else self.low
        hi = self.value if self.high is None else self.high
        if not lo <= self.value <= hi:
            raise ValueError("custom value must lie within its low and high")
        return self


class ParetoObjective(Strict):
    name: Name
    source: Literal["model", "custom"]
    endpoint: Annotated[str, StringConstraints(pattern=r"^[a-z0-9_]{1,64}$")] | None = None
    higher_is_better: bool = True
    window: tuple[Finite, Finite] | None = (
        None  # distance outside [lo, hi] is minimized; overrides higher_is_better
    )
    values: dict[uuid.UUID, CustomValue] | None = None  # custom properties: compound id -> value

    @model_validator(mode="after")
    def _source(self):
        if self.source == "model" and not self.endpoint:
            raise ValueError("a model property needs an endpoint")
        if self.source == "custom" and not self.values:
            raise ValueError("a custom property needs values")
        if self.window is not None and not self.window[0] < self.window[1]:
            raise ValueError("window must have its low end below its high end")
        return self


class ParetoConfig(Strict):
    objectives: list[ParetoObjective] = Field(min_length=2, max_length=MAX_OBJECTIVES)

    @model_validator(mode="after")
    def _unique(self):
        if len({o.name for o in self.objectives}) != len(self.objectives):
            raise ValueError("objective names must be unique")
        return self


class ParetoValue(BaseModel):
    value: float
    low: float | None = None
    high: float | None = None


class ParetoCompound(BaseModel):
    compound_id: str
    label: str | None = None
    smiles: str | None = None
    complete: bool
    on_point_front: bool
    on_interval_front: bool
    dominated_by_point: int
    dominated_by_interval: int
    values: dict[str, ParetoValue] = {}


class ParetoResult(BaseModel):
    objectives: list[str]
    n_compounds: int
    n_scored: int
    front_point: int
    front_interval: int
    missing: dict[str, list[str]]
    compounds: list[ParetoCompound]


def _window_distance(lo: float, hi: float, a: float, b: float) -> tuple[float, float]:
    """(best case, worst case) distance from [a, b] over the interval [lo, hi]."""
    if hi < a:
        near = a - hi
    elif lo > b:
        near = lo - b
    else:
        near = 0.0
    far = max(abs(lo - min(max(lo, a), b)), abs(hi - min(max(hi, a), b)))
    return near, far


def _triple(value: float, low: float, high: float, o: ParetoObjective) -> tuple[float, float, float]:
    if o.window is not None:
        near, far = _window_distance(low, high, *o.window)
        return near, _window_distance(value, value, *o.window)[0], far
    return (low, value, high) if not o.higher_is_better else (-high, -value, -low)


def _model_triple(pred: Prediction, o: ParetoObjective) -> tuple[float, float, float]:
    v = point_value(pred)
    if pred.kind == "regression" and pred.interval_low is not None and pred.interval_high is not None:
        return _triple(v, pred.interval_low, pred.interval_high, o)
    return _triple(v, v, v, o)


def _front(dominates: np.ndarray, ok: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """dominates[i, j]: i dominates j. Only complete compounds take part."""
    d = dominates & ok[:, None] & ok[None, :]
    np.fill_diagonal(d, False)
    counts = d.sum(axis=0)
    return (counts == 0) & ok, counts


def _raw(pred: Prediction) -> ParetoValue:
    v = point_value(pred)
    if pred.kind == "regression" and pred.interval_low is not None and pred.interval_high is not None:
        return ParetoValue(value=v, low=pred.interval_low, high=pred.interval_high)
    return ParetoValue(value=v)


def pareto_fronts(
    compound_ids: list[str],
    predictions: dict[str, dict[str, Prediction]],
    config: ParetoConfig,
    labels: dict[str, tuple[str | None, str | None]] | None = None,
) -> ParetoResult:
    n, k = len(compound_ids), len(config.objectives)
    if n == 0:
        raise RankingError("the project has no compounds")
    opt = np.full((n, k), np.nan)
    pnt = np.full((n, k), np.nan)
    pes = np.full((n, k), np.nan)
    missing: dict[str, list[str]] = {}
    raw: dict[str, dict[str, ParetoValue]] = {cid: {} for cid in compound_ids}
    for j, o in enumerate(config.objectives):
        for i, cid in enumerate(compound_ids):
            if o.source == "model":
                pred = predictions.get(cid, {}).get(o.endpoint or "")
                t = _model_triple(pred, o) if pred is not None else None
                if pred is not None:
                    raw[cid][o.name] = _raw(pred)
            else:
                cv = (o.values or {}).get(uuid.UUID(cid))
                if cv is not None:
                    raw[cid][o.name] = ParetoValue(value=cv.value, low=cv.low, high=cv.high)
                t = (
                    _triple(
                        cv.value,
                        cv.value if cv.low is None else cv.low,
                        cv.value if cv.high is None else cv.high,
                        o,
                    )
                    if cv
                    else None
                )
            if t is None or any(math.isnan(x) for x in t):
                missing.setdefault(o.name, []).append(cid)
            else:
                opt[i, j], pnt[i, j], pes[i, j] = t
    ok = ~np.isnan(pnt).any(axis=1)
    if ok.sum() < 2:
        raise RankingError("fewer than two compounds have a value for every property")
    pdom = np.all(pnt[:, None, :] <= pnt[None, :, :], axis=2) & np.any(
        pnt[:, None, :] < pnt[None, :, :], axis=2
    )
    idom = np.all(pes[:, None, :] <= opt[None, :, :], axis=2) & np.any(
        pes[:, None, :] < opt[None, :, :], axis=2
    )
    fp, cp = _front(pdom, ok)
    fi, ci = _front(idom, ok)
    return ParetoResult(
        objectives=[o.name for o in config.objectives],
        n_compounds=n,
        n_scored=int(ok.sum()),
        front_point=int(fp.sum()),
        front_interval=int(fi.sum()),
        missing=missing,
        compounds=[
            ParetoCompound(
                compound_id=cid,
                label=(labels or {}).get(cid, (None, None))[0],
                smiles=(labels or {}).get(cid, (None, None))[1],
                values=raw[cid],
                complete=bool(ok[i]),
                on_point_front=bool(fp[i]),
                on_interval_front=bool(fi[i]),
                dominated_by_point=int(cp[i]),
                dominated_by_interval=int(ci[i]),
            )
            for i, cid in enumerate(compound_ids)
        ],
    )
