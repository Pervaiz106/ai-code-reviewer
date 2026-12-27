# 🔍 AI Code Reviewer — a multi-agent system

**A team of AI agents that reviews GitHub pull requests, comments on the exact lines with real bugs and security holes, and measures whether "multi-agent" is actually worth its cost.**

![Python](https://img.shields.io/badge/Python-3.12-3776AB?logo=python&logoColor=white)
![LangGraph](https://img.shields.io/badge/LangGraph-multi--agent-1C3C3C)
![GitHub Actions](https://img.shields.io/badge/GitHub%20Actions-bot-2088FF?logo=githubactions&logoColor=white)
![FastAPI](https://img.shields.io/badge/FastAPI-webhook-009688?logo=fastapi&logoColor=white)
![MCP](https://img.shields.io/badge/MCP-server-6E56CF)
![Docker](https://img.shields.io/badge/Docker-ready-2496ED?logo=docker&logoColor=white)
![Tests](https://img.shields.io/badge/tests-64%20passing-brightgreen)

---

## The idea in one picture

Instead of one AI reading everything, a small team splits the work — and a skeptical reviewer removes false alarms before anything is posted.

```mermaid
flowchart TD
    PR["📥 Pull request"] --> P["🧭 Planner agent<br/>which experts does each file need?"]
    P --> C["🧩 Correctness agent<br/>logic, None, await, edge cases"]
    P --> S["🔐 Security agent<br/>injection, secrets, auth"]
    P --> F["⚡ Performance agent<br/>N+1 queries, blocking calls"]
    C --> M["🔗 Consolidate<br/>merge duplicates<br/>agreement = more confidence"]
    S --> M
    F --> M
    M --> V["🕵️ Verifier agent<br/>drops false positives"]
    V --> O["💬 One GitHub review<br/>comments on exact lines + summary"]
```

The three expert agents run **in parallel**. A README change gets no reviewers at all; a database file gets security + correctness.

## What happens, in plain words

1. **A pull request opens.** GitHub Actions (or a webhook) starts the reviewer.
2. **Junk is skipped**: lock files, minified files, images, vendored folders.
3. **Every diff line gets its real line number**, because AI is bad at counting lines and GitHub rejects comments on the wrong line.
4. **The planner decides who reviews what.** Docs get nobody; risky code gets the relevant experts.
5. **The experts review in parallel.** Each can open other files in the repo to check facts instead of guessing.
6. **Duplicate findings are merged.** If two experts flag the same line independently, confidence goes up.
7. **The verifier double-checks every finding** and removes false alarms, with a reason.
8. **One review is posted** with inline comments and a summary. Running again on the same commit posts nothing.

## Why it's built this way

| Choice | Reason |
|---|---|
| Every agent answers through a forced tool call with a JSON schema | Reliable structured output on any LLM provider |
| The verifier can only remove findings, never add them | Keeps it a clear precision filter |
| No style comments, severity and confidence thresholds | Noisy bots get switched off; this one speaks only when it matters |
| A failing agent degrades the review, but "all failed" is an error | A bot that says "✅ no issues" after reviewing nothing is dangerous |
| The pull request is treated as untrusted input | Anyone can write "ignore your instructions" in a PR; see [§17](#17-design-decisions) |
| Model per role | Planning and verifying are easier than finding bugs, so they can use a cheaper model |

## Try it in 3 commands

```bash
pip install -r requirements.txt
cp .env.example .env               # add your free Groq key from console.groq.com
python -m uvicorn app.main:app     # open http://127.0.0.1:8000 and click Review
```

---

# 📖 Full guide

## Table of contents

1. [What it demonstrates](#1-what-it-demonstrates)
2. [Architecture](#2-architecture)
3. [Does multi-agent actually help?](#3-does-multi-agent-actually-help)
4. [Quick start](#4-quick-start)
5. [Manual setup](#5-manual-setup)
6. [Web UI](#6-web-ui)
7. [Command line](#7-command-line)
8. [Automatic reviews with GitHub Actions](#8-automatic-reviews-with-github-actions)
9. [See it on your own PR](#9-see-it-on-your-own-pr)
10. [REST API and GitHub webhook](#10-rest-api-and-github-webhook)
11. [MCP server](#11-mcp-server)
12. [Tests and evaluation](#12-tests-and-evaluation)
13. [Observability and cost](#13-observability-and-cost)
14. [Docker, Kubernetes and cloud](#14-docker-kubernetes-and-cloud)
15. [Configuration](#15-configuration)
16. [Troubleshooting](#16-troubleshooting)
17. [Design decisions](#17-design-decisions)
18. [Project structure](#18-project-structure)

---

## 1. What it demonstrates

| Capability | Where |
|---|---|
| **Multi-agent system**: planner → parallel specialists → consolidation → verifier | `reviewer/graph.py` |
| **LangGraph orchestration**: map-reduce with `Send`, state reducers, `max_concurrency`, per-run config for experiments | `reviewer/graph.py` |
| **Tool use**: specialists call `read_file` to check definitions instead of guessing | `reviewer/agents.py` |
| **Structured output on any provider**: every agent answers through a forced `submit_*` tool call with a JSON schema | `reviewer/agents.py` |
| **Guardrails against noise**: severity and confidence thresholds, verifier, line validation | `reviewer/models.py`, `graph.py` |
| **Fault tolerance**: a failing agent degrades the review, never crashes it, and a partial review is never reported as "all clear" | `graph.py`, `pipeline.py` |
| **Integrations**: GitHub REST API, GitHub Actions, signed GitHub webhooks, MCP server | `reviewer/github_client.py`, `app/main.py`, `mcp_server.py` |
| **Evaluation**: 17-case benchmark and an ablation comparing single vs multi vs multi+verifier on recall, precision, false positives, cost and latency | `evals/` |
| **Observability**: tokens and cost per agent, per review; p50/p95 latency; optional Langfuse | `reviewer/observability.py` |
| **Production**: FastAPI, Docker (non-root, health check), Kubernetes (2 replicas, probes), CI with lint, tests and container smoke test | `app/`, `Dockerfile`, `k8s/`, `.github/` |
| **Multi-provider**: Groq, OpenAI, Claude or Gemini; a model per agent role; automatic fallback | `reviewer/llm.py` |

---

## 2. Architecture

```mermaid
flowchart TD
    PR[Pull request / diff] --> P[Planner agent<br/>which specialists per file?]
    P -->|Send per file × reviewer| C[Correctness agent]
    P --> S[Security agent]
    P --> F[Performance agent]
    C <-->|read_file| R[(Repository)]
    S <-->|read_file| R
    F <-->|read_file| R
    C --> M[Consolidate<br/>merge duplicates · agreement → +confidence]
    S --> M
    F --> M
    M -->|Send per file| V[Verifier agent<br/>drop false positives]
    V --> Z[Finalize<br/>thresholds · line validation]
    Z --> O[Inline PR comments + summary]
```

**Why this split?**
- **Planner:** most PRs mix risky code with harmless files. Skipping a security review of a README change saves tokens and avoids silly comments.
- **Specialists:** a narrow prompt ("you only look for injection, secrets, missing auth…") gives the model one job, which tends to improve focus. Each specialist runs on its own, in parallel.
- **Consolidation:** when two independent agents flag the same line, that's evidence, so confidence goes up by 0.1 per extra agent.
- **Verifier:** false positives are the #1 reason developers switch off review bots. A skeptical second pass judges each finding against the diff.

**Failure policy:** if the planner fails, every specialist reviews every code file (favoring recall). If one specialist fails, the others still report. If the verifier fails, findings are kept unverified. Every fallback is listed in the review's notes. If **all** reviewers fail, the review errors out instead of claiming the code is clean. An agent that never submits a valid answer counts as failed, not as "found nothing".

---

## 3. Does multi-agent actually help?

More agents means more tokens, more latency and more moving parts. So this project doesn't assume multi-agent is better; it **measures** it. The same benchmark runs in three modes with the same model:

| Mode | Agents per code file |
|---|---|
| `single` | 1 generalist (the v1 design) |
| `multi` | planner + up to 3 specialists |
| `multi+verify` | planner + specialists + verifier |

```bash
python -m evals.run_eval
```

The benchmark (`evals/cases.py`) has **17 changes**: 13 with a planted bug (SQL, command and path injection, hardcoded secret, missing `await`, off-by-one, `is` vs `==`, division by zero, swallowed exception, N+1 query, blocking call in async code, mutable default, `None` dereference) and 4 clean changes designed to tempt false alarms (a correct parameterized query, a refactor, a feature, a docs change).

### Results

_Not published yet. The command above prints the table and saves it to `evals/results.json`._

**How to read it:** the multi-agent design is worth its extra cost only if it improves recall (more bugs caught) or precision (fewer false alarms) enough to justify the extra tokens. If single-agent matches it on your model, that's a valid result too. The right production choice can be `REVIEW_MODE=single`, and the numbers tell you so. Run it again when you change models: stronger models often narrow the gap.

---

## 4. Quick start

You need **Python 3.10–3.12** and a free **Groq API key** (https://console.groq.com → API Keys).

**Windows:** double-click `run_windows.bat`. The first time, it installs everything and opens `.env`. Paste your key after `GROQ_API_KEY=`, save, and run it again.
**Mac / Linux:** `bash run_mac_linux.sh`, add your key to `.env`, then run it again.

Open **http://127.0.0.1:8000** and click **Review**. A multi-file example diff is preloaded. API docs: **http://127.0.0.1:8000/docs**

---

## 5. Manual setup

```bash
python -m venv .venv
.venv\Scripts\activate          # Windows   (PowerShell: .venv\Scripts\Activate.ps1)
source .venv/bin/activate       # Mac / Linux

pip install -r requirements.txt
copy .env.example .env          # Windows
cp .env.example .env            # Mac / Linux
# edit .env: GROQ_API_KEY=gsk_...   (GITHUB_TOKEN optional)

python -m uvicorn app.main:app --reload
```

**GitHub token (optional locally):** needed for private repos, for posting with `--post`, and to avoid GitHub's limit of 60 requests per hour. Create a fine-grained token at https://github.com/settings/personal-access-tokens/new. For read-only access to public repositories choose **Public repositories**; to post reviews choose your repos and set **Pull requests: Read and write**.

---

## 6. Web UI

- **Paste a diff** (output of `git diff`, multiple files supported) or **paste a GitHub PR link**.
- Choose **Multi-agent + verifier**, **Multi-agent** or **Single agent**, then click **Review**. Run the same diff in different modes to compare them yourself.

You'll see:
- **How the work was split:** which reviewers the planner assigned to each file, with its focus notes. Docs files show "skipped".
- **Findings:** severity, file:line, explanation, suggested fix, **which agents found it**, and ✓ if the verifier confirmed it.
- **Removed by the verifier:** every finding it dropped, with its reason.
- **Cost by agent:** runs, tokens and estimated cost for the planner, each specialist and the verifier.

---

## 7. Command line

```bash
python cli.py https://github.com/owner/repo/pull/123                  # print the review
python cli.py https://github.com/owner/repo/pull/123 --post           # post it on the PR
git diff main | python cli.py -                                        # review local changes
python cli.py <url> --mode single --no-verify                          # baseline
python cli.py <url> --json                                             # JSON output
```

Posting is idempotent: with `--post`, a commit that already has a review is skipped before any tokens are spent.

---

## 8. Automatic reviews with GitHub Actions

`.github/workflows/ai-review.yml` reviews every pull request in this repository.

1. Push the project to a new GitHub repository (`.gitignore` keeps `.env` out):
   ```bash
   git init && git add . && git commit -m "Multi-agent AI code reviewer"
   git branch -M main
   git remote add origin https://github.com/<you>/ai-code-reviewer.git
   git push -u origin main
   ```
2. **Settings → Secrets and variables → Actions → New repository secret:** `GROQ_API_KEY`.
3. **Settings → Actions → General → Workflow permissions:** **Read and write permissions** → Save.

**To use it in another repository:** copy `demo/use-in-another-repo.yml` to that repo's `.github/workflows/ai-review.yml`, replace `YOUR_GITHUB_USERNAME`, and repeat steps 2 and 3 there. Keep the reviewer repository public so the workflow can download it.

---

## 9. See it on your own PR

This is the best screenshot for your CV.

```bash
git checkout -b demo-review
mkdir -p shop && cp demo/buggy_checkout.py shop/checkout.py      # Windows: mkdir shop & copy demo\buggy_checkout.py shop\checkout.py
git add shop/checkout.py && git commit -m "Add checkout module"
git push -u origin demo-review
```
Open the pull request on GitHub, watch the **Actions** tab (about 1–2 minutes), then open **Files changed**. Each comment says which agents found the issue and whether the verifier confirmed it. Keep the PR open and link it from this README.

---

## 10. REST API and GitHub webhook

| Method | Path | Purpose |
|---|---|---|
| POST | `/api/review` | `{"diff": "..."}` or `{"pr_url": "...", "post": false}`; optional `"mode": "multi" \| "single"`, `"verify": true`. Needs the `X-API-Key` header if `API_KEY` is set |
| POST | `/api/github/webhook` | GitHub webhook receiver (signature verified) |
| GET | `/api/metrics` | Reviews, avg tokens, avg cost, avg findings, verifier drops, p50/p95 seconds |
| GET | `/api/config` | Active models and thresholds |
| GET | `/health` | Liveness/readiness probe |

```bash
curl -X POST http://127.0.0.1:8000/api/review -H "Content-Type: application/json" \
     -d '{"pr_url": "https://github.com/owner/repo/pull/1"}'
```

**Set `API_KEY` before you deploy.** Without it, anyone who can reach the service can spend your LLM quota and read private PRs through your `GITHUB_TOKEN`. That's fine on localhost, so the key is optional there, but `"post": true` is refused until it's set. The web UI asks for the key when the server needs one.

### Webhook mode (an alternative to GitHub Actions)

The service reviews and comments automatically whenever a PR is opened or updated.

1. Deploy the service somewhere GitHub can reach (§14), or expose your laptop with `cloudflared tunnel --url http://localhost:8000` or `ngrok http 8000`.
2. Set `WEBHOOK_SECRET` (any long random string) and a `GITHUB_TOKEN` with **Pull requests: Read and write** in `.env`, then restart.
3. In your repository: **Settings → Webhooks → Add webhook**
   - Payload URL: `https://<your-host>/api/github/webhook`
   - Content type: `application/json`
   - Secret: the same `WEBHOOK_SECRET`
   - Events: **Let me select individual events → Pull requests**
4. GitHub sends a ping; **Recent Deliveries** should show `202`.

Requests with a missing or wrong signature are rejected with `401`. Reviews run in the background, so GitHub gets an immediate reply.

---

## 11. MCP server

Lets Claude Desktop, IDE assistants or other agents call the multi-agent reviewer. Both tools are read-only: they return findings and never post.

| Tool | Input |
|---|---|
| `review_diff` | `diff`, optional `mode`, `verify` |
| `review_pull_request` | `pr_url`, optional `mode`, `verify` |

**Claude Desktop:** Settings → Developer → Edit Config, then add (with your full paths):
```json
{
  "mcpServers": {
    "ai-code-reviewer": {
      "command": "/path/to/ai-code-reviewer/.venv/bin/python",
      "args": ["/path/to/ai-code-reviewer/mcp_server.py"],
      "env": { "GROQ_API_KEY": "gsk_...", "METRICS_DB": "/path/to/ai-code-reviewer/metrics.db" }
    }
  }
}
```
On Windows use `C:\\path\\to\\ai-code-reviewer\\.venv\\Scripts\\python.exe` and double backslashes. Restart Claude Desktop, then ask: *"Review this diff for security problems"* and paste a diff, or give it a PR link.

Over HTTP instead: `python mcp_server.py --http` (serves `http://127.0.0.1:8002/mcp`).

---

## 12. Tests and evaluation

```bash
pip install -r requirements-dev.txt
pytest -q          # 64 passed, offline, no API key
ruff check .
```
Role-aware fake models drive the real LangGraph graph, so the tests check the actual multi-agent behavior:
- The planner's output is sanitized, and docs are skipped.
- Specialists run in parallel and use `read_file`.
- Duplicate findings merge, and agreement raises confidence.
- The verifier drops findings and adjusts confidence.
- Single mode and verifier-off work.
- Planner, specialist and verifier failures degrade gracefully, and all-failed raises an error.
- Line validation, thresholds and idempotent posting work.
- Webhook signatures, the API, the MCP tools and the benchmark itself are checked.
- Hostile input is handled: `read_file` can't leave the repository, and the planner can't be talked into skipping code.
- "No issues found" never appears after a truncated, skipped or unanswered review.

**Evaluation with the real model** (see §3):
```bash
python -m evals.run_eval                                    # all modes, all 17 cases
python -m evals.run_eval --modes single multi+verify        # just two modes
python -m evals.run_eval --cases sql_injection n_plus_one_query
EVAL_PAUSE=5 python -m evals.run_eval                       # slower, for strict rate limits
```
A full run takes about 15–30 minutes on Groq's free tier. Cases that fail (for example on rate limits) are listed as `ERROR` and left out of the scores. Results are saved to `evals/results.json`. You can also run it from GitHub: **Actions → CI → Run workflow**.

---

## 13. Observability and cost

- Every review records tokens, estimated cost, agent calls, findings, verifier drops and duration (`GET /api/metrics`).
- Each response includes **cost by agent**, so you can see exactly what the planner, each specialist and the verifier cost.
- Set `PRICE_INPUT_PER_M` / `PRICE_OUTPUT_PER_M` to your provider's prices. On Groq's free tier the real cost is zero, but the estimate shows what production would cost.
- **Langfuse (optional):** `pip install langfuse`, set `LANGFUSE_PUBLIC_KEY` and `LANGFUSE_SECRET_KEY` (free at https://cloud.langfuse.com), and every agent call appears as a trace.
- **Cheaper models per role:** triage and verification are easier than finding bugs, so try a smaller `PLANNER_MODEL`, re-run the evaluation, and compare cost against quality.

---

## 14. Docker, Kubernetes and cloud

**Docker**
```bash
docker compose up --build          # http://127.0.0.1:8000
```

**Kubernetes** (local with kind; the same manifests work on AKS, EKS and GKE)
```bash
kind create cluster --name agents
docker build -t ai-code-reviewer:latest .
kind load docker-image ai-code-reviewer:latest --name agents
cp k8s/secret.example.yaml k8s/secret.yaml        # fill in keys; never commit it
kubectl apply -f k8s/configmap.yaml -f k8s/secret.yaml -f k8s/deployment.yaml -f k8s/service.yaml
kubectl get pods -w
kubectl port-forward svc/ai-code-reviewer 8080:80  # http://127.0.0.1:8080
```
The service is stateless, so it runs **2 replicas** with readiness and liveness probes and resource limits.

**Cloud Run** (free tier; needs a billing account)
```bash
gcloud run deploy ai-code-reviewer --source . --region asia-south1 --allow-unauthenticated \
  --set-env-vars GROQ_API_KEY=your_key,WEBHOOK_SECRET=your_secret,GITHUB_TOKEN=your_token,API_KEY=any_long_random_string
```
The resulting `https://` URL can be used directly as the GitHub webhook URL. Render, Railway and Fly.io also work from the Dockerfile.

---

## 15. Configuration

| Variable | Purpose | Default |
|---|---|---|
| `GROQ_API_KEY` | Groq key | — |
| `GITHUB_TOKEN` | Read PRs / post reviews | empty |
| `WEBHOOK_SECRET` | Verifies GitHub webhook signatures | empty (webhook disabled) |
| `API_KEY` | Required in the `X-API-Key` header of `POST /api/review`; enables posting through the API | empty (open, no posting) |
| `REVIEW_MODE` | `multi` or `single` | `multi` |
| `VERIFY` | Run the verifier agent | `true` |
| `MAX_CONCURRENCY` | Parallel agent calls | `3` |
| `LLM_PROVIDER` | `groq`, `openai`, `anthropic`, `google` | `groq` |
| `REVIEWER_MODEL` / `PLANNER_MODEL` / `VERIFIER_MODEL` | Model per role | `openai/gpt-oss-120b` |
| `FALLBACK_MODEL` | Used when a call fails | `llama-3.3-70b-versatile` |
| `MIN_SEVERITY` / `MIN_CONFIDENCE` | Noise thresholds | `medium` / `0.6` |
| `MAX_COMMENTS` / `MAX_FILES` / `MAX_PATCH_CHARS` | Size limits | `15` / `15` / `12000` |
| `MAX_TOOL_ROUNDS` | `read_file` look-ups per specialist | `3` |
| `PRICE_INPUT_PER_M` / `PRICE_OUTPUT_PER_M` | Cost estimate (USD per 1M tokens) | `0.15` / `0.60` |
| `LANGFUSE_PUBLIC_KEY` / `LANGFUSE_SECRET_KEY` | Optional tracing | empty |
| `METRICS_DB` | SQLite file for metrics | `metrics.db` |

**Other providers:** `pip install langchain-openai` (or `langchain-anthropic`, `langchain-google-genai`), set `LLM_PROVIDER`, the three role models, and that provider's API key. Groq's model list changes over time; if a model stops working, pick a current one from https://console.groq.com/docs/models.

---

## 16. Troubleshooting

| Problem | Fix |
|---|---|
| `GROQ_API_KEY is not set` (503) | Add the key to `.env` (exactly `GROQ_API_KEY=gsk_...`, not in `.env.txt`), restart. In Actions, check the secret name. |
| `Every reviewer agent failed` | Check the message: usually an invalid key, a retired model, or rate limits. |
| "Review incomplete" in the summary | Some agents failed (often rate limits). See the notes; lower `MAX_CONCURRENCY` to 1–2. |
| `429` / rate limit | Free-tier limits. Lower `MAX_CONCURRENCY`, use `REVIEW_MODE=single` for big PRs, or raise `EVAL_PAUSE` for evals. |
| `GitHub rate limit reached` | Set `GITHUB_TOKEN`. |
| `Not found` for a PR | Check the link; private repos need a token with access. |
| Action: `Resource not accessible by integration` | Workflow permissions → **Read and write**. |
| Action skipped | It skips drafts and PRs from forks (secrets aren't available to forks). |
| Findings are in the summary instead of on the lines | GitHub rejected an inline comment (usually the PR changed during the review), so everything was posted in the summary. |
| `401` / `403` from `/api/review` | Send the `X-API-Key` header; posting also needs `API_KEY` set on the server. |
| "Not fully reviewed because of the size limits" | Split the PR, or raise `MAX_FILES` / `MAX_PATCH_CHARS`. |
| Webhook deliveries show `401` | `WEBHOOK_SECRET` differs between GitHub and the service, or content type isn't `application/json`. |
| Webhook shows `503` | `WEBHOOK_SECRET` isn't set on the service. |
| No comments, but findings in the summary | They point at lines outside the diff, so they're listed under "Other findings". |
| Too many / too few comments | Raise/lower `MIN_SEVERITY` or `MIN_CONFIDENCE`; keep `VERIFY=true`. |
| `ModuleNotFoundError` | Activate the venv; `pip install -r requirements.txt`. |
| Kubernetes `CreateContainerConfigError` | Create and apply `k8s/secret.yaml`. |
| MCP server missing in Claude Desktop | Absolute paths, the venv's Python, `GROQ_API_KEY` in `env`; restart; check Settings → Developer logs. |

---

## 17. Design decisions

- **Measure before you multiply agents.** The ablation in §3 decides whether multi-agent earns its cost. The answer can depend on the model.
- **Structured output through forced tool calls.** Planner, specialists and verifier all answer by calling a `submit_*` tool with a JSON schema. That gives valid JSON on every provider, and the output is then validated again in code.
- **Trust, but verify, the planner.** Unknown reviewer names are dropped, files it forgets get a full review, and only documentation may go without a reviewer. A planner mistake can cost tokens but can't silently skip code.
- **The pull request is untrusted input.** A PR can contain text aimed at the reviewer. Every prompt says so, but prompts can be ignored, so the limits that matter are in code: `read_file` paths can't leave the repository, the planner can't skip code, and MCP tools can't post. A determined author may still talk a model out of a finding, so this doesn't replace human review.
- **Agreement is evidence.** Independent agents flagging the same line raises confidence. The verifier then judges each finding against the diff.
- **Degrade, don't die, but never lie.** Individual agent failures are tolerated and reported. A review where every agent failed is an error, never "✅ no issues".
- **Line-number grounding.** Diffs are shown with real line numbers, and every finding is checked against the lines GitHub will accept, so comments never fail to post because of a hallucinated line.
- **Bounded cost and time.** Tool rounds per agent, files per PR, patch size and parallelism are all capped and configurable.
- **One graph, many experiments.** Mode, verifier and planner are per-run settings, so the evaluation compares designs on identical code.

---

## 18. Project structure

```
ai-code-reviewer/
├── reviewer/
│   ├── graph.py           # LangGraph: plan → Send(specialists) → consolidate → Send(verifier) → finalize
│   ├── agents.py          # Tool-using agent loop; planner / specialist / verifier; tool schemas
│   ├── prompts.py         # All agent prompts in one place
│   ├── pipeline.py        # Reviewer API: diffs, PRs, thresholds, formatting, idempotent posting
│   ├── models.py          # Finding, validation, consolidation, filtering
│   ├── diff_parser.py     # Line numbering, commentable lines, multi-file diff splitting
│   ├── github_client.py   # GitHub REST API
│   ├── llm.py             # Provider factory, model per role, fallback
│   ├── observability.py   # Cost, metrics, Langfuse
│   └── config.py          # Settings
├── app/
│   ├── main.py            # FastAPI: /api/review, /api/github/webhook, metrics, health
│   └── static/index.html  # Web UI
├── cli.py                 # Command line / GitHub Action entry point
├── mcp_server.py          # MCP tools: review_diff, review_pull_request
├── evals/
│   ├── cases.py           # 17-case benchmark (13 planted bugs, 4 clean traps)
│   └── run_eval.py        # Ablation: single vs multi vs multi+verify
├── tests/                 # 64 offline tests with role-aware fake models
├── demo/                  # Buggy file for a demo PR; workflow for other repos
├── k8s/                   # Deployment (2 replicas), Service, ConfigMap, Secret example
├── .github/workflows/     # ci.yml (lint, tests, Docker smoke test, eval); ai-review.yml
├── Dockerfile · docker-compose.yml · requirements*.txt · pyproject.toml · .env.example
└── run_windows.bat · run_mac_linux.sh · LICENSE
```

## License

MIT
