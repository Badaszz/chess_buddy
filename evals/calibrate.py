# evals/calibrate.py   usage: python evals/calibrate.py export runs/v1.judged.jsonl
import argparse
import csv
import io
import json
import os
import random
import statistics as st
from pathlib import Path

import chess
import chess.pgn

ROOT_DIR = Path(__file__).resolve().parents[1]
LABEL_FIELDS = [
    "case_id", "sample", "question", "reply", "judge_faithfulness",
    "human_faithfulness", "fen", "ply", "side_to_move",
]


def repo_path(path):
    path = Path(path)
    return path if path.is_absolute() else ROOT_DIR / path


def export(judged_path, n=30, out="evals/human_labels.csv"):
    with repo_path(judged_path).open(encoding="utf-8") as f:
        rows = [json.loads(line) for line in f if line.strip()]
    rows = [r for r in rows if r.get("judge")]
    random.Random(1).shuffle(rows)
    output_path = repo_path(out)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    with output_path.open("w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["case_id", "sample", "question", "reply", "judge_faithfulness", "human_faithfulness"])
        for r in rows[:n]:      # hide the judge score from yourself while labeling: delete that column first
            w.writerow([r["case_id"], r["sample"], r["question"], r["final"], r["judge"]["faithfulness"], ""])
    print(f"wrote {output_path}")


def agreement(path="evals/human_labels.csv"):
    with repo_path(path).open(newline="", encoding="utf-8") as f:
        rows = [r for r in csv.DictReader(f) if r["human_faithfulness"]]
    if not rows:
        raise ValueError(f"No human labels found in {repo_path(path)}")
    j, h = [int(r["judge_faithfulness"]) for r in rows], [int(r["human_faithfulness"]) for r in rows]
    within1 = sum(abs(a - b) <= 1 for a, b in zip(j, h)) / len(rows)
    print(f"n={len(rows)} within-1 agreement={within1:.0%} pearson={st.correlation(j, h):.2f}")


def load_jsonl(path):
    with repo_path(path).open(encoding="utf-8") as f:
        return [json.loads(line) for line in f if line.strip()]


def build_position(case):
    game = chess.pgn.read_game(io.StringIO(case["pgn"]))
    if game is None:
        raise ValueError(f"Case {case.get('id')} has invalid PGN")
    ply = int(case["ply"])
    board = game.board()
    if ply < 0:
        raise ValueError(f"Case {case.get('id')} has a negative ply")
    moves_applied = 0
    for index, move in enumerate(game.mainline_moves()):
        if index >= ply:
            break
        board.push(move)
        moves_applied += 1
    if moves_applied != ply:
        raise ValueError(f"Case {case.get('id')} requests ply {ply}, beyond the end of its PGN")
    return board


def save_labels(path, rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary_path = path.with_suffix(path.suffix + ".tmp")
    with temporary_path.open("w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=LABEL_FIELDS, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)
        f.flush()
        os.fsync(f.fileno())
    os.replace(temporary_path, path)


def rate(judged_path, cases_path="evals/cases.jsonl", out="evals/human_labels.csv"):
    judged_rows = load_jsonl(judged_path)
    cases = load_jsonl(cases_path)
    cases_by_id = {str(case["id"]): case for case in cases}
    if len(cases_by_id) != len(cases):
        raise ValueError(f"Duplicate case IDs in {repo_path(cases_path)}")

    positions = {}
    for row in judged_rows:
        case_id = str(row["case_id"])
        if case_id not in cases_by_id:
            raise ValueError(f"Case {case_id!r} from the run is missing in {repo_path(cases_path)}")
        if case_id not in positions:
            positions[case_id] = build_position(cases_by_id[case_id])

    output_path = repo_path(out)
    existing_rows = []
    if output_path.exists():
        with output_path.open(newline="", encoding="utf-8") as f:
            existing_rows = list(csv.DictReader(f))
    labels = {
        (str(row.get("case_id", "")), str(row.get("sample", ""))): row
        for row in existing_rows
    }

    pending = [
        row for row in judged_rows
        if not labels.get((str(row["case_id"]), str(row["sample"])), {}).get("human_faithfulness")
    ]
    if not pending:
        print("No unrated outputs. Existing human ratings were left unchanged.")
        return

    for index, row in enumerate(pending, 1):
        case_id, sample = str(row["case_id"]), str(row["sample"])
        case, board = cases_by_id[case_id], positions[case_id].copy()
        ply = int(case["ply"])
        board_text = str(board)
        side_to_move = "White" if board.turn == chess.WHITE else "Black"
        print(f"\n[{index}/{len(pending)}] Case {case_id}, sample {sample}, ply {ply}")
        print(f"Side to move: {side_to_move}")
        print(board_text)
        print(f"\nQuestion:\n{row['question']}")
        print(f"\nCoach reply:\n{row['final']}")
        print("\nRate faithfulness (1 = unsupported/invented, 5 = fully supported).")

        while True:
            answer = input("Score [1-5], s to skip, q to quit: ").strip().lower()
            if answer == "q":
                print(f"Stopped. Ratings saved to {output_path}")
                return
            if answer == "s":
                break
            if answer in {"1", "2", "3", "4", "5"}:
                previous = labels.get((case_id, sample), {})
                labels[(case_id, sample)] = {
                    **previous,
                    "case_id": case_id,
                    "sample": sample,
                    "question": row["question"],
                    "reply": row["final"],
                    "judge_faithfulness": (row.get("judge") or {}).get("faithfulness", ""),
                    "human_faithfulness": answer,
                    "fen": board.fen(),
                    "ply": str(ply),
                    "side_to_move": side_to_move,
                }
                save_labels(output_path, list(labels.values()))
                print(f"Saved rating {answer}.")
                break
            print("Enter a score from 1 to 5, s to skip, or q to quit.")

    print(f"Finished. Ratings saved to {output_path}")


def main():
    parser = argparse.ArgumentParser(description="Calibrate automated chess-coach ratings.")
    subparsers = parser.add_subparsers(dest="command", required=True)
    export_parser = subparsers.add_parser("export", help="export a random sample for labeling")
    export_parser.add_argument("judged_run")
    export_parser.add_argument("--n", type=int, default=30)
    export_parser.add_argument("--out", default="evals/human_labels.csv")
    agreement_parser = subparsers.add_parser("agreement", help="compare human and judge scores")
    agreement_parser.add_argument("labels", nargs="?", default="evals/human_labels.csv")
    rate_parser = subparsers.add_parser(
        "rate", help="interactively rate outputs while viewing their chess positions"
    )
    rate_parser.add_argument("judged_run")
    rate_parser.add_argument("--cases", default="evals/cases.jsonl")
    rate_parser.add_argument("--out", default="evals/human_labels.csv")
    args = parser.parse_args()

    if args.command == "export":
        if args.n < 1:
            parser.error("--n must be at least 1")
        export(args.judged_run, args.n, args.out)
    elif args.command == "agreement":
        agreement(args.labels)
    else:
        rate(args.judged_run, args.cases, args.out)


if __name__ == "__main__":
    main()