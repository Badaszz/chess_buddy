# evals/report.py   usage: python evals/report.py runs/v1.judged.jsonl [runs/v2.judged.jsonl]
import json, random, statistics as st, sys
from collections import defaultdict
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parents[1]


def load(p):
    path = Path(p)
    if not path.is_absolute():
        path = ROOT_DIR / path
    with path.open(encoding="utf-8") as f:
        return [json.loads(line) for line in f if line.strip()]


def pct(xs, p):
    xs = sorted(xs); return xs[min(len(xs) - 1, round(p / 100 * (len(xs) - 1)))]


def summarize(rows):
    n, j = len(rows), [r["judge"] for r in rows if r.get("judge")]
    flag = defaultdict(int)
    for r in rows:
        for k in r["flags"]: flag[k] += 1
    return {
        "n": n,
        "first_pass": round(sum(not r["first_bad"] for r in rows) / n, 3),
        "fallback_rate": round(sum(r["fallback"] for r in rows) / n, 3),
        "flag_rates": {k: round(v / n, 3) for k, v in sorted(flag.items())},
        "judge": {k: round(st.mean(x[k] for x in j), 2) for k in ("faithfulness", "relevance", "insight", "clarity")} if j else None,
        "latency_p50_p95": (pct([r["latency_s"] for r in rows], 50), pct([r["latency_s"] for r in rows], 95)),
        "avg_words": round(st.mean(r["words"] for r in rows)),
        "avg_completion_tokens": round(st.mean(r["completion_tokens"] or 0 for r in rows)),
    }


def by_tag(rows, key=lambda r: not r["first_bad"]):
    d = defaultdict(list)
    for r in rows:
        for t in r["tags"]: d[t].append(key(r))
    return {t: f"{st.mean(v):.0%} (n={len(v)})" for t, v in sorted(d.items())}


def case_means(rows, f):
    d = defaultdict(list)
    for r in rows: d[r["case_id"]].append(f(r))
    return {k: st.mean(v) for k, v in d.items()}


def paired_bootstrap(a, b, iters=5000, seed=0):
    """Resample CASES, not rows: the samples of one case are not independent."""
    rng, ids = random.Random(seed), sorted(set(a) & set(b))
    diffs = [b[i] - a[i] for i in ids]
    boots = sorted(st.mean(rng.choices(diffs, k=len(diffs))) for _ in range(iters))
    return st.mean(diffs), boots[int(.025 * iters)], boots[int(.975 * iters)]


if __name__ == "__main__":
    if not sys.argv[1:]:
        raise SystemExit("usage: python evals/report.py <run.jsonl> [<comparison-run.jsonl>]")
    runs = [load(p) for p in sys.argv[1:]]
    for p, rows in zip(sys.argv[1:], runs):
        print(p, json.dumps(summarize(rows), indent=2)); print("first-pass by tag:", by_tag(rows), "\n")
    if len(runs) == 2:
        metrics = {"first_pass": lambda r: float(not r["first_bad"]), "any_soft_flag": lambda r: float(bool(r["flags"])),
                   "faithfulness": lambda r: (r.get("judge") or {}).get("faithfulness", 0),
                   "insight": lambda r: (r.get("judge") or {}).get("insight", 0)}
        for name, f in metrics.items():
            d, lo, hi = paired_bootstrap(case_means(runs[0], f), case_means(runs[1], f))
            verdict = "REAL" if lo > 0 or hi < 0 else "noise"
            print(f"B - A  {name:14s} {d:+.3f}  95% CI [{lo:+.3f}, {hi:+.3f}]  {verdict}")