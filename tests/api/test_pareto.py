"""Pareto fronts: hand-checked domination, interval-aware fronts, windows and user-supplied properties."""

import uuid

import pytest
from pydantic import ValidationError

from backend.ranking.engine import RankingError
from backend.ranking.pareto import ParetoConfig, ParetoObjective, pareto_fronts
from backend.schemas.contracts import Prediction, UncertaintyBreakdown

MV = uuid.uuid4()
BD = UncertaintyBreakdown(ensemble_disagreement=0.5, similarity_to_training=0.3, assay_noise=0.2)
IDS = [str(uuid.uuid4()) for _ in range(4)]


def reg(ep, v, w=0.5):
    return Prediction(
        endpoint=ep,
        kind="regression",
        model_version_id=MV,
        ensemble_n=5,
        value=v,
        interval_low=v - w,
        interval_high=v + w,
        coverage=0.9,
        sample_size=10,
        method_note="t",
        breakdown=BD,
    )


def model(name, endpoint, **kw):
    return ParetoObjective(name=name, source="model", endpoint=endpoint, **kw)


def preds(a, b, width=0.1):
    return {
        cid: {"p": reg("p", x, width), "q": reg("q", y, width)} for cid, x, y in zip(IDS, a, b, strict=True)
    }


def flags(res):
    return [(c.on_point_front, c.on_interval_front) for c in res.compounds]


def test_point_front_and_dominance_counts():
    cfg = ParetoConfig(objectives=[model("P", "p"), model("Q", "q")])
    res = pareto_fronts(IDS, preds([5, 4, 3, 5], [1, 2, 3, 0.5]), cfg)
    assert [c.on_point_front for c in res.compounds] == [True, True, True, False]
    assert res.compounds[3].dominated_by_point == 1 and res.front_point == 3


def test_interval_aware_front_keeps_what_the_error_bars_cannot_separate():
    cfg = ParetoConfig(objectives=[model("P", "p"), model("Q", "q")])
    res = pareto_fronts(IDS, preds([5, 4.95, 3, 5], [1, 1.05, 3, 0.95], width=1.0), cfg)
    assert res.front_interval > res.front_point
    assert flags(res)[3] == (False, True)


def test_lower_is_better_and_values_come_back_in_original_units():
    cfg = ParetoConfig(objectives=[model("P", "p", higher_is_better=False), model("Q", "q")])
    res = pareto_fronts(IDS, preds([1, 2, 3, 4], [1, 2, 3, 4]), cfg)
    assert res.front_point == 4
    assert res.compounds[0].values["P"].value == 1


def test_window_objective_minimizes_distance_outside_the_window():
    cfg = ParetoConfig(objectives=[model("P", "p", window=(1, 3)), model("Q", "q")])
    res = pareto_fronts(IDS, preds([2, 4, 0, 2], [1, 1, 1, 0]), cfg)
    assert [c.on_point_front for c in res.compounds] == [True, False, False, False]


def test_custom_property_and_missing_values():
    custom = ParetoObjective(
        name="Vina",
        source="custom",
        higher_is_better=False,
        values={
            uuid.UUID(IDS[0]): {"value": -9},
            uuid.UUID(IDS[1]): {"value": -7, "low": -8, "high": -6},
            uuid.UUID(IDS[2]): {"value": -8},
        },
    )
    res = pareto_fronts(
        IDS, preds([5, 4, 3, 5], [1, 2, 3, 0.5]), ParetoConfig(objectives=[model("P", "p"), custom])
    )
    assert res.missing == {"Vina": [IDS[3]]} and res.n_scored == 3
    assert not res.compounds[3].complete and not res.compounds[3].on_point_front
    assert res.compounds[1].values["Vina"].low == -8


def test_validation():
    with pytest.raises(ValidationError):
        ParetoConfig(objectives=[model("P", "p")])
    with pytest.raises(ValidationError):
        ParetoConfig(objectives=[model("P", "p"), model("P", "q")])
    with pytest.raises(ValidationError):
        ParetoObjective(name="x", source="custom")
    with pytest.raises(ValidationError):
        ParetoObjective(name="x", source="model", endpoint="p", window=(3, 1))
    with pytest.raises(ValidationError):
        ParetoObjective(
            name="x", source="custom", values={uuid.UUID(IDS[0]): {"value": 1, "low": 2, "high": 3}}
        )


def test_needs_two_scored_compounds():
    with pytest.raises(RankingError):
        pareto_fronts(
            IDS,
            {IDS[0]: {"p": reg("p", 1), "q": reg("q", 1)}},
            ParetoConfig(objectives=[model("P", "p"), model("Q", "q")]),
        )
