# Chess Buddy

Chess Buddy is a browser-based chess game and coaching application. A player can play against Stockfish, inspect engine analysis, review a finished game, and ask a language-model coach questions grounded in engine-generated facts about a position.

The project is under active development. The evaluation results below describe the artifacts currently in `runs/`; they are an interim snapshot, not a benchmark or a claim of production-level quality.

## Project scope

- **Play:** Start a game as White, Black, or a randomly selected color; choose an engine strength; make legal moves; take back moves; resign; and export the game as PGN.
- **Analyze:** Request an evaluation and multiple candidate lines for a position.
- **Review:** Analyze each position in a game, classify moves, estimate move accuracy, and display an evaluation graph and best-move suggestions.
- **Chess coach:** Ask free-form questions or use prompts to explain the last move, ask for a plan, or compare the played move with the engine's choice. Beginner/intermediate coaching levels are available. Replies stream to the browser.
- **Grounding and safeguards:** Stockfish-derived facts are passed to the coach; responses are checked for chess moves absent from those facts. The service can request a correction or fall back to a facts-only reply.
- **Persistence:** Game records, chat, and cached analysis use SQLAlchemy with SQLite by default and PostgreSQL support through configuration.
- **Accounts and usage controls:** Google sign-in is handled by Supabase; the FastAPI backend verifies Supabase JWTs with PyJWT. User records track questions and game results. Admins can manage unlimited Gmail accounts and optionally restrict access to that list.
- **LLM controls:** Coaching is capped at 300 output tokens per completion and a configurable 10,000-token global daily reservation budget by default. Ordinary accounts may ask once per 10 minutes and five times per UTC day; unlimited Gmail accounts bypass that question quota. If LLM replies are unavailable, the coach offers only rule-based threats, planning, and who-is-better prompts.
- **Evaluation tools:** Build PGN-derived test cases, run model responses, judge outputs, summarize runs, and compare automated faithfulness ratings with interactive human ratings.

## Evaluation priority

Evaluation is a current project priority. The workflow below is active and the results are preliminary: the saved run is small. The coach and judge use separate models. Evaluation of the judge against interactive human ratings will be done soon; once calibration is complete, report the human-agreement result as evidence about judge reliability, not as another coach-performance score.

### Current evaluation snapshot

Artifacts in `runs/` are an **in-progress evaluation snapshot**, last updated November 3, 2026. `v1.jsonl` contains 48 responses: 16 cases with 3 samples each. The coach model is `qwen/qwen3.8-27b`; all 48 rows in `v1.judged.jsonl` have scores from the separate judge model, `openai/gpt-oss-120b`.

| Metric | Current result |
|---|---:|
| Cases / responses | 16 / 48 |
| Samples per case | 3 |
| First-pass move validation | 45/48 (93.8%) |
| Facts-only fallbacks | 2/48 (4.2%) |
| Responses with parsed judge scores | 48/48 |
| Mean judge faithfulness | 4.25 / 5 |
| Mean judge relevance | 4.83 / 5 |
| Mean judge insight | 3.81 / 5 |
| Mean judge clarity | 4.96 / 5 |
| Median / p95 latency | 1.22 s / 21.27 s |
| Mean response length | 86 words |
| Mean completion tokens | 127 |

These are descriptive results from a small, sampled set, not statistical evidence of general performance. The run uses separate coach and judge models, but the judge scores are not yet validated against human ratings. The judge-human calibration step below, planned soon, is needed before treating them as reliable measures of coach quality. This is not a complete large-scale evaluation.

### Evaluation workflow

The evaluation scripts are intended to be run with the repository's Python environment. Run the commands below from the repository root. `report.py` and `calibrate.py` resolve relative data paths from the repository root; the dataset builder, standalone runner, and judge resolve their input/output paths from the current working directory. When launching those scripts from another directory, pass absolute paths or paths relative to that directory. Scripts that load backend settings use Pydantic's `.env` file for the current working directory; if your settings are in `backend/.env` and you run an evaluation from the repository root, export the required variables into your shell first.

#### 1. Build cases from PGNs

`evals/build_dataset.py` samples positions from PGN files and generates cases such as bad-move explanations, random positions, legal alternative-move questions, and adversarial or off-topic prompts. The generator is deterministic for a fixed input set.

```powershell
.\.venv\Scripts\python.exe evals\build_dataset.py --pgns data\pgns --out evals\cases.jsonl --n 200
```

#### 2. Run the coach model

Use `evals/run_offline_standalone.py`. It computes facts from each case, requests model responses, checks mentioned moves, retries once when unsupported moves are found, and records a facts-only fallback if the retry still fails. Results are JSONL; each sample is written as it completes. `--resume` skips existing case/sample results in the output.

```powershell
.\.venv\Scripts\python.exe evals\run_offline_standalone.py `
  --cases evals\cases.jsonl --model <model-id> --samples 3 `
  --out runs\experiment.jsonl --resume
```

The older `evals/run_offline.py` is not the supported runner at present: it imports prompt/check modules that are not in the current backend.

#### 3. Judge and report

`evals/judge.py` asks a configured model to score faithfulness, relevance, insight, and clarity and list unsupported claims. Use a judge model different from the response model for a more independent assessment. Judgements are saved incrementally; `--resume` reuses valid results and retries missing or malformed ones.

```powershell
.\.venv\Scripts\python.exe evals\judge.py runs\experiment.jsonl --judge-model <different-model-id>
.\.venv\Scripts\python.exe evals\report.py runs\experiment.judged.jsonl
```

If judging is interrupted or some outputs are invalid, rerun with `--resume`:

```powershell
.\.venv\Scripts\python.exe evals\judge.py runs\experiment.jsonl --judge-model <same-judge-model> --resume
```

`judge.py` writes a sibling `*.judged.jsonl` file. `report.py` summarizes first-pass validation, fallbacks, latency, response length, and available judge scores. For two runs, it also bootstraps paired differences by case:

```powershell
.\.venv\Scripts\python.exe evals\report.py runs\baseline.judged.jsonl runs\experiment.judged.jsonl
```

#### 4. Evaluate the judge against human ratings

Human calibration evaluates whether the automated judge's faithfulness scores agree with human assessment; it is a check on the judge, not a direct measure of coach quality. Use the interactive `rate` command to see an ASCII board for each output, along with the side to move, question, and reply. Rate faithfulness from 1–5; ratings are saved after each answer. `s` skips an output and `q` quits. Existing ratings are skipped on rerun. After enough examples are rated, compare human scores with the judge scores:

```powershell
.\.venv\Scripts\python.exe evals\calibrate.py rate runs\experiment.judged.jsonl
```

The default cases and labels are `evals/cases.jsonl` and `evals/human_labels.csv`. Compare completed human labels with the automated faithfulness scores using:

```powershell
.\.venv\Scripts\python.exe evals\calibrate.py agreement
```

## Architecture

```text
Browser (Next.js / React)
  ├─ chessboard, game controls, evaluation bar/graph, review UI, coach chat
  └─ HTTP API + Server-Sent Events
          │
          ▼
FastAPI backend
  ├─ game, analysis, review-job, and chat routes
  ├─ python-chess: board/PGN handling and legal move notation
  ├─ EngineManager: queued Stockfish UCI processes, caching, and priorities
  ├─ facts/scoring: evaluations, candidate lines, move quality, and position facts
  ├─ coach: prompt construction, model streaming, move validation, correction/fallback
  └─ SQLAlchemy async persistence
          ├─ SQLite (default for local development)
          └─ Supabase PostgreSQL (deployment)
```

The frontend is in `frontend/`. It uses Next.js, React, `chess.js`, `react-chessboard`, and Supabase Auth; `NEXT_PUBLIC_API_URL` selects the backend URL. The backend is in `backend/app/`, with FastAPI routes in `backend/app/routes/`. Stockfish performs chess calculation; the language model is used to explain supplied facts rather than calculate moves. The backend calls the configured OpenAI-compatible API (Groq by default) for coaching.

`backend/app/engine.py` owns Stockfish workers and an in-memory analysis cache. `analysis_service.py` also caches engine results in the database. The review endpoint creates an in-memory background job and the frontend polls for progress. Chat messages are streamed using Server-Sent Events and stored per game position.

The backend Docker image installs Stockfish and runs one Uvicorn worker. `render.yaml` describes the backend Render service. Production setup for Supabase, Render, and Vercel is documented in [setup.md](./setup.md). Local frontend and backend development are separate processes.

## Local development

Requirements: Python 3.11+ (the deployment image uses Python 3.12), Node.js/npm, and a Stockfish executable. The repository includes a Windows Stockfish binary under `backend/stockfish/`; configure its path for your machine.

For the full local-first workflow—including Supabase Google OAuth, environment files, launching both services, and a smoke-test checklist—follow [setup.md](./setup.md#2-test-locally-before-deploying) before deploying.

From the repository root, create a Python environment and install backend dependencies:

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r backend\requirements.txt
```

Create `backend/.env` for local backend settings. At minimum, configure `STOCKFISH_PATH` to the Stockfish executable and set the model API values if you want LLM coaching:

```dotenv
STOCKFISH_PATH=stockfish/stockfish-windows-x86-64-universal.exe
DATABASE_URL=sqlite+aiosqlite:///./chessbuddy.db
GROQ_API_KEY=your-key
GROQ_MODEL=your-model
SUPABASE_URL=https://your-project-ref.supabase.co
# Only for Supabase projects that use HS256 JWT signing:
SUPABASE_JWT_SECRET=your-project-jwt-secret
LLM_MAX_OUTPUT_TOKENS=300
LLM_DAILY_TOKEN_LIMIT=10000
```

Keep real credentials local; do not commit them. The backend loads `.env` relative to its working directory, so start it from `backend/`:

```powershell
Set-Location backend
..\.venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8000
```

In another terminal, install and start the frontend:

```powershell
Set-Location frontend
npm install
npm run dev
```

Set `NEXT_PUBLIC_API_URL=http://localhost:8000`, `NEXT_PUBLIC_SUPABASE_URL`, and `NEXT_PUBLIC_SUPABASE_ANON_KEY` in `frontend/.env.local` to use Google sign-in locally. Configure the local callback URL in Supabase as described in [setup.md](./setup.md). Open `http://localhost:3000`. The backend health endpoint is `http://localhost:8000/health`.

## Tests and checks

Backend tests are under `backend/tests/` (install `pytest` in the environment if it is not already available). For example:

```powershell
Set-Location backend
..\.venv\Scripts\python.exe -m pytest tests
```

Frontend checks are available from `frontend/`:

```powershell
Set-Location frontend
npm run lint
npm run build
```
