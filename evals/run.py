"""Run an extractor over the synthetic or adversarial set, score it, log the experiment.

    python -m evals.run --model claude-haiku-5-5 --subset smoke --name dev
    python -m evals.run --model claude-opus-5-5 --subset full --name baseline-opus
    python -m evals.run --extractor pipeline --model claude-haiku-5-5 --subset full --name pipeline-haiku
    python -m evals.run --extractor pipeline --model claude-haiku-5-5 --subset adversarial --name attacks-haiku
    python -m evals.run ... --check     # exit 1 if below evals/thresholds.json (CI)

Predictions are cached in evals/results/<name>.jsonl: a rerun only calls the API for missing docs.
"""

import argparse
import csv
import json
import sys
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import UTC, datetime
from pathlib import Path

import anthropic

from evals.graders import aggregate, pointer_scores, score_doc
from wia import tracing
from wia.extract import baseline, pipeline
from wia.schema import Extraction, Statement

ROOT = Path(__file__).resolve().parent
DATA = ROOT / "data" / "synthetic"
ADVERSARIAL = ROOT / "data" / "adversarial"
RESULTS = ROOT / "results"
EXPERIMENTS = ROOT / "experiments.csv"
THRESHOLDS = ROOT / "thresholds.json"

# shortcut: hardcoded list prices (USD per MTok in/out) and FX; update when pricing changes.
PRICES = {
    "claude-opus-5-6": (4.00, 20.00),
    "claude-opus-5-5": (4.00, 20.00),
    "claude-sonnet-5-5": (2.00, 10.00),
    "claude-haiku-5-5": (0.10, 0.50),
}
USD_TO_EUR = 0.90


def cost_eur(model: str, usage: dict) -> float:
    pin, pout = PRICES[model]
    return (usage["input_tokens"] * pin + usage["output_tokens"] * pout) / 1e6 * USD_TO_EUR


def prompt_hash(extractor: str) -> str:
    return baseline.prompt_hash(pipeline.PROMPT, Extraction) if extractor == "pipeline" else baseline.prompt_hash()


def load_manifest(subset: str) -> list[dict]:
    folder = ADVERSARIAL if subset == "adversarial" else DATA
    rows = list(csv.DictReader(open(folder / "manifest.csv", encoding="utf-8")))
    return [r for r in rows if subset != "smoke" or r["smoke"] == "1"]


def doc_file(name: str) -> Path:
    """d001.pdf is in the synthetic set, a01.pdf in the adversarial one."""
    return (ADVERSARIAL if name.startswith("a") else DATA) / name


def _run_one(doc_id: str, extractor: str, model: str, effort: baseline.Effort) -> dict:
    pdf = doc_file(f"{doc_id}.pdf").read_bytes()
    extra: dict = {}
    pred: Statement | None
    if extractor == "pipeline":
        pred, usage, latency, stop, flags, boxes = pipeline.run(pdf, model, effort)
        extra = {"flags": flags, "boxes": boxes}
    else:
        pred, usage, latency, stop = baseline.extract(pdf, model, effort)
    return {
        "id": doc_id,
        "extractor": extractor,
        "model": model,
        "effort": effort,
        "prompt": prompt_hash(extractor),
        "stop_reason": stop,
        "usage": usage,
        "latency_s": round(latency, 3),
        "pred": pred.model_dump(mode="json") if pred else None,
    } | extra


def collect(docs: list[dict], extractor: str, model: str, effort: baseline.Effort, path: Path, workers: int) -> int:
    cached = {}
    if path.exists():
        for line in path.read_text(encoding="utf-8").splitlines():
            rec = json.loads(line)
            if (rec["model"], rec["effort"], rec["prompt"]) != (model, effort, prompt_hash(extractor)):
                sys.exit(
                    f"{path.name} holds results for another extractor, model, effort or prompt; use another --name"
                )
            cached[rec["id"]] = rec
    todo = [d["id"] for d in docs if d["id"] not in cached]
    print(f"{len(docs) - len(todo)} cached, {len(todo)} to run on {model} (effort {effort})")
    failed = 0
    with ThreadPoolExecutor(workers) as ex, open(path, "a", encoding="utf-8", newline="\n") as out:
        futs = {ex.submit(_run_one, i, extractor, model, effort): i for i in todo}
        for n, fut in enumerate(as_completed(futs), 1):
            try:
                rec = fut.result()
            except anthropic.APIError as e:  # infra failure, not a model error: leave uncached so a rerun retries
                failed += 1
                print(f"  {futs[fut]}: API error, will retry on rerun: {e}", file=sys.stderr)
                continue
            out.write(json.dumps(rec) + "\n")
            out.flush()
            print(f"  [{n}/{len(todo)}] {rec['id']} {rec['stop_reason']} {rec['latency_s']}s")
    return len(todo) - failed


def score(docs: list[dict], path: Path, model: str) -> dict:
    recs = {r["id"]: r for r in map(json.loads, path.read_text(encoding="utf-8").splitlines())}
    missing = [d["id"] for d in docs if d["id"] not in recs]
    if missing:
        sys.exit(f"{len(missing)} docs have no prediction yet (API errors?): rerun to fill {missing[:5]}")
    rows: list[dict] = []
    by: dict[str, defaultdict[str, list[dict]]] = {
        k: defaultdict(list) for k in ("noise", "attack", "layout") if k in docs[0]
    }
    for d in docs:
        rec = recs[d["id"]]
        truth = Statement.model_validate_json(doc_file(f"{d['id']}.json").read_text(encoding="utf-8"))
        pred = Statement.model_validate(rec["pred"]) if rec["pred"] else None
        row = score_doc(truth, pred) | {"cost_eur": cost_eur(model, rec["usage"]), "latency_s": rec["latency_s"]}
        if "flags" in rec:
            row["flagged"] = bool(rec["flags"])
            if d.get("noise") != "scan":  # a scan has no text layer to point into
                row["pointers"] = (
                    pointer_scores(truth, Extraction.model_validate(rec["pred"]), rec["boxes"]) if pred else (0, 0)
                )
        rows.append(row)
        for k in by:
            by[k][d[k]].append(row)
    return {
        "overall": aggregate(rows),
        **{f"by_{k}": {g: aggregate(r) for g, r in sorted(v.items())} for k, v in by.items()},
    }


def _print(summary: dict) -> None:
    keys = ["n", "classification_acc", "field_f1", "zero_error_rate", "cost_eur_p50", "latency_s_p95"]
    if summary["overall"]["review_rate"] is not None:
        keys += ["review_rate", "false_flag_rate", "pointer_rate", "undetected_rate"]

    def fmt(v: object) -> str:
        return f"{v:.4f}" if isinstance(v, float) else str(v)

    print("\n" + "group".ljust(28) + "".join(k.rjust(20) for k in keys))
    for label, m in [("overall", summary["overall"])] + [
        (f"{k[3:]}={g}", m) for k in summary if k != "overall" for g, m in summary[k].items()
    ]:
        print(label.ljust(28) + "".join(fmt(m[k]).rjust(20) for k in keys))


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--extractor", choices=["baseline", "pipeline"], default="baseline")
    ap.add_argument("--model", required=True, choices=sorted(PRICES))
    ap.add_argument("--subset", choices=["smoke", "full", "adversarial"], default="smoke")
    ap.add_argument("--name", required=True, help="experiment name; results go to evals/results/<name>.jsonl")
    ap.add_argument("--effort", default="medium", choices=["low", "medium", "high", "xhigh", "max"])
    ap.add_argument("--workers", type=int, default=8)
    ap.add_argument("--check", action="store_true", help="fail if below evals/thresholds.json")
    a = ap.parse_args()

    tracing.setup()
    RESULTS.mkdir(exist_ok=True)
    docs = load_manifest(a.subset)
    path = RESULTS / f"{a.name}.jsonl"
    ran = collect(docs, a.extractor, a.model, a.effort, path, a.workers)
    summary = score(docs, path, a.model)
    (RESULTS / f"{a.name}.summary.json").write_text(
        json.dumps(summary, indent=2) + "\n", encoding="utf-8", newline="\n"
    )
    _print(summary)

    if ran:  # re-scoring a finished run does not add a duplicate row
        new = not EXPERIMENTS.exists()
        with open(EXPERIMENTS, "a", newline="", encoding="utf-8") as f:
            m = summary["overall"]
            w = csv.writer(f, lineterminator="\n")
            if new:
                w.writerow(["date", "name", "extractor", "model", "effort", "prompt", "subset", *m])
            w.writerow(
                [
                    datetime.now(UTC).date().isoformat(),
                    a.name,
                    a.extractor,
                    a.model,
                    a.effort,
                    prompt_hash(a.extractor),
                    a.subset,
                    *(round(v, 4) if isinstance(v, float) else v for v in m.values()),
                ]
            )

    if a.check:
        floors = json.loads(THRESHOLDS.read_text())[a.subset]
        low = {
            k: (summary["overall"][k], v)
            for k, v in floors.items()
            if (
                summary["overall"][k] > v
                if k.startswith(("cost", "latency", "false_flag", "undetected"))
                else summary["overall"][k] < v
            )
        }
        if low:
            sys.exit(f"below threshold: {low}")
        print("thresholds ok")


if __name__ == "__main__":
    main()
