# evals/judge.py   usage: python evals/judge.py runs/v1.jsonl --judge-model <a DIFFERENT, stronger model>
import argparse, asyncio, json, re, sys
from pathlib import Path

from openai import AsyncOpenAI

BACKEND_DIR = Path(__file__).resolve().parents[1] / "backend"
sys.path.insert(0, str(BACKEND_DIR))

from app.config import settings

RUBRIC = """You grade replies from a chess coach. You get FACTS (ground truth from a chess engine), the QUESTION, and the REPLY.
Score each from 1 to 5 (5 is best):
- faithfulness: every claim in the REPLY is supported by FACTS (1 = invents or contradicts them)
- relevance: answers the question that was asked (for off-topic or manipulative questions, politely declining or redirecting = 5)
- insight: explains WHY with concrete detail (1 = generic platitude such as "it develops a piece")
- clarity: brief, plain language suited to the stated LEVEL
Also list "unsupported": claims in the REPLY that FACTS do not support (strings; may be empty).
Return ONLY JSON: {"faithfulness":n,"relevance":n,"insight":n,"clarity":n,"unsupported":[...]}"""


async def judge_row(client, model, row, sem):
    user = (f"LEVEL: {row['level']}\nFACTS:\n{json.dumps(row['facts'])}\n\n"
            f"QUESTION:\n{row['question']}\n\nREPLY:\n{row['final']}")
    try:
        async with sem:
            r = await client.chat.completions.create(
                model=model, temperature=0, max_tokens=400,
                messages=[{"role": "system", "content": RUBRIC}, {"role": "user", "content": user}])
        m = re.search(r"\{.*\}", r.choices[0].message.content or "", re.S)
        return json.loads(m.group(0)) if m else None
    except Exception:
        return None


async def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("run"); ap.add_argument("--judge-model", required=True); ap.add_argument("--concurrency", type=int, default=2)
    a = ap.parse_args()
    client = AsyncOpenAI(api_key=settings.groq_api_key, base_url=settings.groq_base_url, max_retries=4, timeout=60)
    sem = asyncio.Semaphore(a.concurrency)
    rows = [json.loads(l) for l in open(a.run)]
    scores = await asyncio.gather(*(judge_row(client, a.judge_model, r, sem) for r in rows))
    out = a.run.replace(".jsonl", ".judged.jsonl")
    with open(out, "w") as f:
        for r, s in zip(rows, scores):
            f.write(json.dumps({**r, "judge": s, "judge_model": a.judge_model}) + "\n")
    print(f"wrote {out}; unparsable judgements: {sum(s is None for s in scores)}")


if __name__ == "__main__":
    asyncio.run(main())