"""Run offline coach cases with the default prompt and available move validation.

Example:
python evals/run_offline_standalone.py --cases evals/cases.jsonl --model <id> --out runs/v1.jsonl
Add --resume to continue an interrupted run with the same output file.
"""
import argparse
import asyncio
import hashlib
import json
import os
import sys
import time
from pathlib import Path

import chess
from openai import AsyncOpenAI

BACKEND_DIR = Path(__file__).resolve().parents[1] / "backend"
sys.path.insert(0, str(BACKEND_DIR))

from app.chess_utils import position_at
from app.coach import build_messages, correction, fallback_text, validate
from app.config import settings
from app.db import init_db
from app.engine import EngineManager
from app.facts import build_facts, extract_whatif, norm

QUICK = {
    "explain_move": "Explain the last move: was it good or bad, and why?",
    "plan": "What's a good plan for the side to move here?",
    "why_not_best": "Why was the engine's preferred move better than the move that was just played?",
}


async def generate(client, semaphore, model, messages, temperature):
    async with semaphore:
        started = time.monotonic()
        response = await client.chat.completions.create(
            model=model,
            messages=messages,
            max_tokens=500,
            temperature=temperature,
        )
    return (
        (response.choices[0].message.content or "").strip(),
        time.monotonic() - started,
        response.usage.completion_tokens if response.usage else None,
    )


def case_signature(case):
    serialized = json.dumps(case, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(serialized.encode("utf-8")).hexdigest()


def load_completed(output_path, model, temperature, signatures):
    completed = set()
    if not output_path.exists():
        return completed

    with output_path.open("r+b") as output_file:
        content = output_file.read()
        if content and not content.endswith(b"\n"):
            last_line_start = content.rfind(b"\n") + 1
            try:
                record = json.loads(content[last_line_start:])
            except (json.JSONDecodeError, UnicodeDecodeError):
                output_file.seek(last_line_start)
                output_file.truncate()
                content = content[:last_line_start]
            else:
                content += b"\n"
                output_file.seek(0, os.SEEK_END)
                output_file.write(b"\n")
                if isinstance(record, dict) and "case_id" in record and "sample" in record:
                    completed.add((str(record["case_id"]), int(record["sample"])))

        for line in content.splitlines():
            try:
                record = json.loads(line)
            except (json.JSONDecodeError, UnicodeDecodeError) as exc:
                raise ValueError(f"Invalid JSON in resume output {output_path}: {exc}") from exc
            if not isinstance(record, dict) or "case_id" not in record or "sample" not in record:
                raise ValueError(f"Invalid result record in resume output {output_path}")
            case_id = str(record["case_id"])
            if record.get("model") not in (None, model):
                raise ValueError(
                    f"Resume output {output_path} contains model {record['model']!r}, "
                    f"not the requested model {model!r}"
                )
            if record.get("temperature") not in (None, temperature):
                raise ValueError(
                    f"Resume output {output_path} contains a different temperature"
                )
            recorded_signature = record.get("case_signature")
            if recorded_signature and signatures.get(case_id) != recorded_signature:
                raise ValueError(
                    f"Case {case_id!r} differs from the case used to create "
                    f"resume output {output_path}"
                )
            completed.add((case_id, int(record["sample"])))
    return completed


async def run_case(em, client, semaphore, case, args, completed, output_file, write_lock):
    board, previous_board, last_move, _ = position_at(case["pgn"], case["ply"])
    player_color = chess.WHITE if case.get("player_color", "white") == "white" else chess.BLACK
    action = case.get("action")
    question = QUICK[action] if action else case["question"]
    skip = {norm(previous_board.san(last_move))} if last_move and previous_board else set()
    whatif = extract_whatif(question, board, skip)
    facts, allowed, _ = await build_facts(
        em, board, previous_board, last_move, player_color, whatif
    )
    level = case.get("level", "intermediate")
    messages = build_messages(facts, [], question, level)

    tags = set(case.get("tags", [])) | {action or "free"}
    if whatif:
        tags.add("whatif")
    if facts.get("last_move"):
        tags.add("lm_" + facts["last_move"]["class"])
    if facts["hanging"]:
        tags.add("hanging")
    if facts["eval"]["mate_in"] is not None:
        tags.add("mate")

    for sample in range(args.samples):
        key = (str(case["id"]), sample)
        if key in completed:
            continue
        first_text, elapsed, tokens = await generate(
            client, semaphore, args.model, messages, args.temperature
        )
        first_bad = validate(first_text, allowed)
        final_text, fallback, retry_bad = first_text, False, []

        if first_bad:
            retry_messages = messages + [
                {"role": "assistant", "content": first_text},
                {"role": "user", "content": correction(first_bad)},
            ]
            retry_text, retry_elapsed, _ = await generate(
                client, semaphore, args.model, retry_messages, args.temperature
            )
            elapsed += retry_elapsed
            retry_bad = validate(retry_text, allowed)
            if retry_bad:
                final_text = fallback_text(facts, "validator")
                fallback = True
            else:
                final_text = retry_text

        result = {
            "case_id": case["id"],
            "sample": sample,
            "tags": sorted(tags),
            "question": question,
            "level": level,
            "facts": facts,
            "first_text": first_text,
            "final": final_text,
            "first_bad": first_bad,
            "retry_bad": retry_bad,
            "fallback": fallback,
            "flags": {"unsupported_moves": validate(final_text, allowed)},
            "latency_s": round(elapsed, 2),
            "completion_tokens": tokens,
            "words": len(final_text.split()),
            "model": args.model,
            "temperature": args.temperature,
            "case_signature": case_signature(case),
        }
        async with write_lock:
            output_file.write(json.dumps(result, ensure_ascii=False) + "\n")
            output_file.flush()
            completed.add(key)


async def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cases", default="evals/cases.jsonl")
    parser.add_argument("--out", required=True)
    parser.add_argument("--model", default=settings.groq_model)
    parser.add_argument("--samples", type=int, default=3)
    parser.add_argument("--temperature", type=float, default=0.3)
    parser.add_argument("--concurrency", type=int, default=2)
    parser.add_argument(
        "--resume",
        action="store_true",
        help="skip completed case/sample results already in --out",
    )
    args = parser.parse_args()

    if args.samples < 1:
        parser.error("--samples must be at least 1")
    if args.concurrency < 1:
        parser.error("--concurrency must be at least 1")
    if not args.model:
        parser.error("provide --model or set GROQ_MODEL")
    if not settings.groq_api_key:
        parser.error("set GROQ_API_KEY before running")

    with open(args.cases, encoding="utf-8") as cases_file:
        cases = [json.loads(line) for line in cases_file if line.strip()]

    output_path = Path(args.out)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    signatures = {str(case["id"]): case_signature(case) for case in cases}
    if len(signatures) != len(cases):
        parser.error("each input case must have a unique id")
    completed = (
        load_completed(output_path, args.model, args.temperature, signatures)
        if args.resume else set()
    )
    if not args.resume:
        output_path.write_text("", encoding="utf-8")

    pending_cases = [
        case for case in cases
        if any((str(case["id"]), sample) not in completed for sample in range(args.samples))
    ]
    if not pending_cases:
        print("All requested case samples are already present in the output.")
        return

    await init_db()
    engine = EngineManager()
    await engine.start()
    client = AsyncOpenAI(
        api_key=settings.groq_api_key,
        base_url=settings.groq_base_url,
        max_retries=4,
        timeout=60,
    )
    semaphore = asyncio.Semaphore(args.concurrency)
    case_semaphore = asyncio.Semaphore(4)
    write_lock = asyncio.Lock()

    async def guarded(case):
        async with case_semaphore:
            await run_case(
                engine, client, semaphore, case, args,
                completed, output_file, write_lock,
            )

    try:
        with output_path.open("a", encoding="utf-8") as output_file:
            tasks = [asyncio.create_task(guarded(case)) for case in pending_cases]
            try:
                await asyncio.gather(*tasks)
            except BaseException:
                for task in tasks:
                    task.cancel()
                await asyncio.gather(*tasks, return_exceptions=True)
                raise
    finally:
        await client.close()
        await engine.stop()


if __name__ == "__main__":
    asyncio.run(main())
