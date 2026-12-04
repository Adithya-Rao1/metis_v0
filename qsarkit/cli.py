"""Command line: qsar fetch | curate | train | report | predict."""

from __future__ import annotations

import argparse
from pathlib import Path

import pandas as pd

from .data import curate
from .workflow import Config, predict, run


def _fetch(a) -> None:
    from .chembl import fetch_activities

    df = fetch_activities(a.target, a.standard_type)
    df.to_csv(a.out, index=False)
    print(f"{len(df)} records written to {a.out}")


def _confidence(a) -> None:
    from .chembl import add_confidence

    df = add_confidence(pd.read_csv(a.input), a.target)
    df.to_csv(a.out or a.input, index=False)
    print(f"confidence score found for {int(df.confidence_score.notna().sum())} of {len(df)} rows")


def _curate(a) -> None:
    df = pd.read_csv(a.input)
    out, rep = curate(
        df,
        smiles_col=a.smiles_col,
        value_col=a.value_col,
        unit_col=a.unit_col,
        unit=None if a.unit_col else a.unit,
        relation_col=a.relation_col,
        flag_spread=a.flag_spread,
        id_col=a.id_col,
        pactivity_col=a.pactivity_col,
        assay_col=a.assay_col,
        confidence_col=a.confidence_col,
        min_confidence=a.min_confidence,
    )
    out.to_csv(a.out, index=False)
    for k, v in rep.items():
        print(f"{k}: {v}")


def _train(a) -> None:
    cfg = Config(features=a.features, split=a.split, models=tuple(a.models.split(",")), seed=a.seed)
    cfg.holdout = a.holdout or []
    res = run(pd.read_csv(a.input), cfg, a.out)
    t = res["test"]
    print(f"best model {res['best_model']}: test RMSE {t['rmse']:.2f}, R2 {t['r2']:.2f}, n={t['n']}")


def _report(a) -> None:
    from .report import make_report

    print(make_report(a.run))


def _predict(a) -> None:
    smiles = a.smiles or Path(a.file).read_text().split()
    print(predict(a.run, smiles).to_string(index=False))


def main(argv=None) -> None:
    p = argparse.ArgumentParser(prog="qsar")
    sub = p.add_subparsers(dest="cmd", required=True)
    f = sub.add_parser("fetch", help="download ChEMBL activities for a target")
    f.add_argument("target")
    f.add_argument("--standard-type", default="IC50")
    f.add_argument("--out", default="activities.csv")
    f.set_defaults(fn=_fetch)
    k = sub.add_parser("confidence", help="add the ChEMBL assay confidence score to a downloaded file")
    k.add_argument("input")
    k.add_argument("target")
    k.add_argument("--out", default=None, help="default: overwrite the input")
    k.set_defaults(fn=_confidence)
    c = sub.add_parser("curate", help="standardize structures and merge replicates")
    c.add_argument("input")
    c.add_argument("--out", default="curated.csv")
    c.add_argument("--smiles-col", default="canonical_smiles")
    c.add_argument("--value-col", default="standard_value")
    c.add_argument("--unit-col", default="standard_units")
    c.add_argument("--unit", default="nM")
    c.add_argument("--relation-col", default="standard_relation")
    c.add_argument("--id-col", default="molecule_chembl_id")
    c.add_argument("--flag-spread", type=float, default=1.0)
    c.add_argument("--assay-col", default=None, help="split replicate variability into within- and between-assay")
    c.add_argument("--confidence-col", default=None)
    c.add_argument("--min-confidence", type=int, default=None, help="e.g. 8; needs --confidence-col")
    c.add_argument("--pactivity-col", default=None, help="use this column (e.g. pchembl_value) as pActivity")
    c.set_defaults(fn=_curate)
    t = sub.add_parser("train", help="split, select, validate and save a model")
    t.add_argument("input")
    t.add_argument("--out", default="run")
    t.add_argument("--features", default="morgan")
    t.add_argument("--split", default="scaffold", choices=["scaffold", "cluster", "random"])
    t.add_argument("--models", default="mean,ridge,rf,gbm,svr")
    t.add_argument("--holdout", nargs="*", help="SMILES forced into the test set (e.g. a drug to predict blind)")
    t.add_argument("--seed", type=int, default=0)
    t.set_defaults(fn=_train)
    r = sub.add_parser("report", help="write report.md and figures into a run folder")
    r.add_argument("run")
    r.set_defaults(fn=_report)
    q = sub.add_parser("predict", help="predict with a saved run")
    q.add_argument("run")
    g = q.add_mutually_exclusive_group(required=True)
    g.add_argument("--smiles", nargs="+")
    g.add_argument("--file", help="text file of whitespace-separated SMILES")
    q.set_defaults(fn=_predict)
    a = p.parse_args(argv)
    a.fn(a)


if __name__ == "__main__":
    main()
