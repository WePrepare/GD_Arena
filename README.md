# GD Platform

A real-time, multi-participant group discussion platform with an agentic AI evaluation system. Candidates join a virtual room, discuss a topic over audio and video, and are evaluated on what they say and how they behave in the group. Every score traces to a transcript timestamp or a measured quantity.

The full specification is `claude/docs/design.md`, and the working context and architecture invariants are in `claude/claude.md`. It is not deployed anywhere: it runs on one machine at `localhost`.

## Architecture

Four pipelines run in parallel. The first is decoupled from the rest, so an LLM, STT or evaluation failure can never terminate or degrade a live discussion.

```
A. Live discussion    browser ─WebRTC─> LiveKit ─> other participants
                      browser ─WebSocket─> control plane (timer, roster)
B. Speech             mic ─> 45s windows ─> object store ─> Whisper
                          ─> speaker mapping ─> transcript segments (Postgres)
C. Live understanding chunk + previous state + metrics ─> Observer Agent ─> rolling state (observations only)
D. Final evaluation   transcript + state + metrics ─> Supervisor ─> specialist agents
                          ─> deterministic aggregator (code) ─> Synthesis agent + scoring tools ─> report
```

Three things are deliberately not done by a language model:

| Concern | Why it is code |
|---|---|
| Speaking time, turns, interruptions, latency | Directly measurable, and an estimate would be less accurate and not reproducible |
| The final score | A fixed weighted formula over per-dimension scores, so it is reproducible and comparable across sessions |
| Speaker attribution | Each browser records only its own microphone, so attribution is exact by construction |

## Run

Double-click `start.bat` (or run `.\start.ps1`). It starts Docker Desktop if needed, brings up the containers, runs migrations, rebuilds the frontend only if its source changed, opens the backend and frontend, waits until both answer, and opens http://localhost:5214. It is safe to re-run.

| Service | Address |
|---|---|
| Frontend (Next.js) | http://localhost:5214 |
| Backend API | http://localhost:8114 (OpenAPI at `/docs`) |
| WebSocket control plane | ws://localhost:8114/ws/sessions/{id} |
| LiveKit | ws://localhost:7880 |
| PostgreSQL | localhost:5442 |
| Redis | localhost:6389 |
| MinIO API and console | http://localhost:9010 and http://localhost:9011 |
| Grafana | http://localhost:8314 |

Every port is bound to `127.0.0.1` and is GD's own in the platform's `PORTS.txt` (API 8114, web 5214), so GD runs beside every other module without a clash.

### Without Docker (AI-agent demo)

SQLite replaces Postgres, `REDIS_URL=disabled` makes Redis calls fail instantly, recordings use the local filesystem, and agents publish no media. Real audio and video between people doesn't work (no LiveKit), but transcription and evaluation do.

```powershell
$env:DATABASE_URL = "sqlite+aiosqlite:///./gd_local.db"
$env:REDIS_URL = "disabled"
.\.venv\Scripts\alembic.exe upgrade head
.\.venv\Scripts\python.exe -m uvicorn services.main:app --host 127.0.0.1 --port 8114
cd frontend; npm run build; npm start
```

### Inside the AI Interviewer platform

`start_gd.bat` runs GD the platform's way (API 8114, web 5214, no Docker), and Platform_Shell's `start.bat` calls it.

- **Sign-in is the platform's.** The shell's `/gd` page frames GD's `/platform` page, which trades the platform's identity for GD's own tokens (`POST /api/v1/auth/platform`, on only with `PLATFORM_BRIDGE=1`).
- **Results reach the skill graph.** After each report, a platform student's scores go to M04 as `gd_contribution` observations quoting their own lines, if they have practice consent there. Four dimensions map to M04's communication concepts (`services/ai_platform/skill_graph.py`). Content and leadership have no honest match and stay in GD's report.
- **Model key.** The first `GROQ_API_KEYS` entry in `keys.txt` beside the repos, read into the API's process only.

## Test

```bash
./.venv/Scripts/python.exe -m pytest -q
```

301 tests run against in-memory SQLite with stubbed STT, LLM and object storage. No Docker, Redis, model download or API key is needed.

## Real STT and evaluation (optional)

Both default to deterministic offline stubs, so a fresh checkout runs the whole pipeline. The stubs are visibly synthetic.

- **Real transcription:** install `services/requirements-speech.txt` and set `STT_PROVIDER=whisper` (or leave `auto`).
- **Real evaluation:** install `anthropic` or `openai`, then set `LLM_PROVIDER`, `LLM_MODEL` and `LLM_API_KEY` in `.env`.

No agent, prompt, aggregator or contract differs between providers. `services/speech/stt.py` and `services/llm/` are the only files that know a vendor exists.

## A discussion, step by step

1. Register a host account and some candidate accounts.
2. The host creates a GD (topic, type, duration, capacity). The type decides which evaluator agents run.
3. Candidates join with the six-character code and mark themselves ready.
4. The host starts. Preparation runs, then the clock. The topic is released only then.
5. They talk over LiveKit. The control plane broadcasts the timer and roster, and each browser uploads 45-second windows of its own microphone.
6. Time runs out (or the host ends it). The session moves `LIVE → ENDING → ENDED` and an evaluation job is enqueued.
7. The Supervisor selects agents by GD type and builds one evidence packet per candidate. It dispatches one call per specialist covering all candidates (5 calls for a 6-person technical GD rather than 30). Validated results go to the deterministic aggregator, and a Synthesis agent writes each narrative.
8. Each candidate sees their own report. The host also sees the group report. Notifications are rows, so they survive being offline.

A host can also invite a registered candidate by email, which reserves a seat and a label. They still join through the normal code path, and an unanswered invitation never blocks the start.

## Design decisions

- **The evaluation workflow is a LangGraph state graph** (`services/evaluation/graph.py`): `plan → evaluate (dynamic fan-out) → collect → aggregate → synthesise`, with an exit to `END` if every specialist fails. The `aggregate` node runs no model. `EVALUATION_ENGINE=native` runs the same stages under plain asyncio with identical scores.
- **Batched dispatch.** `EVALUATION_STRATEGY=per_dimension` (the default) sends each specialist one call covering every candidate, and `per_candidate` sends one per pair. Both produce identical downstream data. The prompt says that 5 means "average for this dimension", not "average for this group", and the response is checked for duplicated or skipped candidates.
- **The synthesis agent has tools, not arithmetic.** It calls `compute_final_score()` (no arguments, reads the stored evaluation) and `score_if(dimension, hypothetical_score)` (re-runs the aggregator and stores nothing). The narrative can be arithmetically true while unable to move the real score, and every tool call is recorded on the report.

## Contracts

`claude/docs/contracts/*.schema.json` are the source of truth for every cross-component shape. They are mirrored as Pydantic models in `services/common/contracts.py` and validated against the schema files at runtime, so a model and its contract can't drift silently.

| Contract | Produced by | Consumed by |
|---|---|---|
| `transcript_segment` | Speech pipeline | Metrics, observer, evaluators |
| `candidate_metrics` | Metrics engine (code) | Behaviour agent, aggregator |
| `rolling_state` | Observer Agent | Supervisor, final evaluation |
| `evaluation_job` | Session end | Queue, supervisor |
| `evaluation_output` | Evaluator agents | Aggregator, report |

## Reliability

| Failure | What happens |
|---|---|
| LLM unavailable | The discussion is unaffected. Evaluation waits and retries, and the Observer keeps the previous state |
| STT fails on a chunk | The chunk is marked failed, the audio is kept, and `POST /transcript/reprocess` replays it |
| A candidate disconnects | Marked `DISCONNECTED`, the session continues, and they can reconnect |
| An evaluator agent fails | Isolated. Its weight is redistributed and the result is flagged for human review. The candidate isn't scored zero |
| An evaluation job is delivered twice | The `(session_id, evaluation_version)` unique constraint converges on one report |
| Redis is down | Events are dropped with a warning. Postgres holds the truth and a sweep re-enqueues lost jobs |
| The backend restarts mid-session | The clock is derived from stored timestamps, so it resumes correctly |

## Scope

Built to the MVP scope in design section 55: a single Observer, a single evaluation path, Redis Streams (not Kafka), no vector database and one instance of everything. The Counsellor Agent (section 53) is deferred, and its data is already exposed at `GET /api/v1/me/history`. The scaling and production topology in sections 42 and 56 are the target on paper and are not built.
