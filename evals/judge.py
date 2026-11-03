"""Judge a coach run.

Example:
python evals/judge.py runs/v1.jsonl --judge-model <different-model> --resume
"""
import argparse
import asyncio
import json
import os
from pathlib import Path
import re
import sys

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
Return a single JSON object only: {"faithfulness":n,"relevance":n,"insight":n,"clarity":n,"unsupported":[...]}"""
SCORE_KEYS = ("faithfulness", "relevance", "insight", "clarity")


def parse_judgement(content):
    if not content:
        return None, "empty response"
    decoder = json.JSONDecoder()
    for index, character in enumerate(content):
        if character != "{":
            continue
        try:
            result, _ = decoder.raw_decode(content[index:])
        except json.JSONDecodeError:
            continue
        if not isinstance(result, dict):
            continue
        scores_valid = all(
            isinstance(result.get(key), int)
            and not isinstance(result.get(key), bool)
            and 1 <= result[key] <= 5
            for key in SCORE_KEYS
        )
        unsupported = result.get("unsupported")
        if scores_valid and isinstance(unsupported, list) and all(
            isinstance(item, str) for item in unsupported
        ):
            return result, None

    scores = {}
    for key in SCORE_KEYS:
        match = re.search(rf'"{key}"\s*:\s*([1-5])(?:\s*[,}}])', content)
        if match is None:
            scores = {}
            break
        scores[key] = int(match.group(1))
    if scores:
        return {
            **scores,
            "unsupported": None,
        }, "truncated response; unsupported claims list is incomplete"
    return None, "response did not contain a valid judgement JSON object"


async def judge_row(client, model, row, sem):
    user = (
        f"LEVEL: {row['level']}\nFACTS:\n{json.dumps(row['facts'], ensure_ascii=False)}\n\n"
        f"QUESTION:\n{row['question']}\n\nREPLY:\n{row['final']}"
    )
    try:
        async with sem:
            response = await client.chat.completions.create(
                model=model,
                temperature=0,
                max_tokens=1600,
                messages=[
                    {"role": "system", "content": RUBRIC},
                    {"role": "user", "content": user},
                ],
            )
        raw = response.choices[0].message.content or ""
        judgement, error = parse_judgement(raw)
        if error:
            return {
                "judge": judgement,
                "judge_error": error,
                "judge_raw": raw,
                "judge_finish_reason": response.choices[0].finish_reason,
                "judge_completion_tokens": (
                    response.usage.completion_tokens if response.usage else None
                ),
            }
        return {"judge": judgement, "judge_error": None}
    except Exception as exc:
        return {
            "judge": None,
            "judge_error": f"{type(exc).__name__}: {exc}",
        }


def write_rows(path, rows):
    temp_path = path.with_suffix(path.suffix + ".tmp")
    with temp_path.open("w", encoding="utf-8", newline="\n") as output:
        for row in rows:
            output.write(json.dumps(row, ensure_ascii=False) + "\n")
        output.flush()
        os.fsync(output.fileno())
    os.replace(temp_path, path)


async def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("run")
    parser.add_argument("--judge-model", required=True)
    parser.add_argument("--concurrency", type=int, default=1)
    parser.add_argument(
        "--resume",
        action="store_true",
        help="reuse valid judgements in the sibling .judged.jsonl and retry missing ones",
    )
    args = parser.parse_args()
    if args.concurrency < 1:
        parser.error("--concurrency must be at least 1")
    if not settings.groq_api_key:
        parser.error("set GROQ_API_KEY before running")

    input_path = Path(args.run)
    output_path = input_path.with_name(input_path.stem + ".judged.jsonl")
    with input_path.open(encoding="utf-8") as source:
        rows = [json.loads(line) for line in source if line.strip()]

    existing = []
    if args.resume and output_path.exists():
        with output_path.open(encoding="utf-8") as judged_file:
            existing = [json.loads(line) for line in judged_file if line.strip()]
        if len(existing) != len(rows):
            parser.error("resume file does not have the same number of rows as the input run")
        for index, record in enumerate(existing):
            if record.get("case_id") != rows[index].get("case_id") or record.get("sample") != rows[index].get("sample"):
                parser.error("resume file row order/content does not match the input run")
            if record.get("judge") is not None and record.get("judge_model") != args.judge_model:
                parser.error(
                    f"resume file contains a judgement from {record.get('judge_model')!r}; "
                    f"requested {args.judge_model!r}"
                )

    judged_rows = []
    pending = []
    for index, row in enumerate(rows):
        prior = existing[index] if existing else {}
        if prior.get("judge") is not None and not prior.get("judge_error"):
            judged_rows.append(prior)
        else:
            judged_rows.append({**row, "judge": None, "judge_model": args.judge_model})
            pending.append(index)

    if not args.resume:
        write_rows(output_path, judged_rows)
    if not pending:
        print(f"All {len(rows)} judgements already exist in {output_path}")
        return

    client = AsyncOpenAI(
        api_key=settings.groq_api_key,
        base_url=settings.groq_base_url,
        max_retries=4,
        timeout=60,
    )
    semaphore = asyncio.Semaphore(args.concurrency)
    write_lock = asyncio.Lock()

    async def process(index):
        result = await judge_row(client, args.judge_model, rows[index], semaphore)
        async with write_lock:
            judged_rows[index] = {
                **rows[index],
                **result,
                "judge_model": args.judge_model,
            }
            await asyncio.to_thread(write_rows, output_path, judged_rows)
        return result

    try:
        tasks = [asyncio.create_task(process(index)) for index in pending]
        try:
            outcomes = await asyncio.gather(*tasks)
        except BaseException:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            raise
    finally:
        await client.close()

    failures = [result for result in outcomes if result.get("judge_error")]
    print(
        f"wrote {output_path}; judged {len(outcomes)} rows; "
        f"responses with parse/API diagnostics: {len(failures)}"
    )
    for error, count in sorted(
        {
            result["judge_error"]: sum(
                item["judge_error"] == result["judge_error"] for item in failures
            )
            for result in failures
        }.items()
    ):
        print(f"  {count}: {error}")


if __name__ == "__main__":
    asyncio.run(main())
