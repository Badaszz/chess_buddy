"""python -m evals.run_offline --cases evals/cases.jsonl --model <id> --variant v1 --samples 3 --out runs/v1.jsonl"""
import argparse, asyncio, json, os, sys, time
from pathlib import Path

import chess
from openai import AsyncOpenAI

BACKEND_DIR = Path(__file__).resolve().parents[1] / "backend"
sys.path.insert(0, str(BACKEND_DIR))

from app.chess_utils import position_at
from app.coach import PROMPTS, build_messages, correction, fallback_text, validate
from app.checks import run_all
from app.config import settings
from app.db import init_db
from app.engine import EngineManager
from app.facts import build_facts, extract_whatif, norm
from app.routes.chat import QUICK


async def gen(client, sem, model, messages, temperature):
    async with sem:
        t0 = time.monotonic()
        r = await client.chat.completions.create(model=model, messages=messages, max_tokens=500, temperature=temperature)
    return ((r.choices[0].message.content or "").strip(), time.monotonic() - t0,
            r.usage.completion_tokens if r.usage else None)


async def run_case(em, client, sem, case, a):
    board, prev, last, _ = position_at(case["pgn"], case["ply"])
    uc = chess.WHITE if case.get("player_color", "white") == "white" else chess.BLACK
    question = QUICK[case["action"]] if case.get("action") else case["question"]
    skip = {norm(prev.san(last))} if last is not None and prev is not None else set()
    whatif = extract_whatif(question, board, skip)
    facts, allowed, _ = await build_facts(em, board, prev, last, uc, whatif)
    level = case.get("level", "intermediate")
    msgs = build_messages(facts, [], question, level, system=PROMPTS[a.variant])

    tags = set(case.get("tags", [])) | {case.get("action") or "free"}
    if whatif: tags.add("whatif")
    if facts.get("last_move"): tags.add("lm_" + facts["last_move"]["class"])
    if facts["hanging"]: tags.add("hanging")
    if facts["eval"]["mate_in"] is not None: tags.add("mate")

    rows = []
    for s in range(a.samples):
        text, dt, toks = await gen(client, sem, a.model, msgs, a.temperature)
        first_bad = validate(text, allowed)
        final, fallback = text, False
        if first_bad:                                         # mimic production: one correction retry, then facts-only
            retry = msgs + [{"role": "assistant", "content": text}, {"role": "user", "content": correction(first_bad)}]
            text2, dt2, _ = await gen(client, sem, a.model, retry, a.temperature)
            dt += dt2
            if validate(text2, allowed):
                final, fallback = fallback_text(facts, "validator"), True
            else:
                final = text2
        rows.append({"case_id": case["id"], "sample": s, "tags": sorted(tags), "question": question, "level": level,
                     "facts": facts, "first_text": text, "final": final, "first_bad": first_bad, "fallback": fallback,
                     "flags": {} if fallback else run_all(final, facts, allowed, board, prev),
                     "latency_s": round(dt, 2), "completion_tokens": toks, "words": len(final.split()),
                     "model": a.model, "variant": a.variant})
    return rows


async def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--cases", default="evals/cases.jsonl"); ap.add_argument("--out", required=True)
    ap.add_argument("--model", default=settings.groq_model); ap.add_argument("--variant", default="v1")
    ap.add_argument("--samples", type=int, default=3); ap.add_argument("--temperature", type=float, default=0.3)
    ap.add_argument("--concurrency", type=int, default=2)     # LLM calls in flight: keep low on free tiers
    a = ap.parse_args()

    await init_db()                                           # local SQLite caches engine evals across runs
    em = EngineManager(); await em.start()
    client = AsyncOpenAI(api_key=settings.groq_api_key, base_url=settings.groq_base_url, max_retries=4, timeout=60)
    sem, case_sem = asyncio.Semaphore(a.concurrency), asyncio.Semaphore(4)
    cases = [json.loads(l) for l in open(a.cases)]

    async def guarded(c):
        async with case_sem:
            return await run_case(em, client, sem, c, a)

    results = await asyncio.gather(*(guarded(c) for c in cases))
    os.makedirs(os.path.dirname(a.out) or ".", exist_ok=True)
    with open(a.out, "w") as f:
        for rows in results:
            for r in rows:
                f.write(json.dumps(r) + "\n")
    await em.stop()


if __name__ == "__main__":
    asyncio.run(main())