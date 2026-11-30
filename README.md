---
title: CrossCheck
emoji: 🛡️
colorFrom: sky
colorTo: indigo
sdk: docker
app_port: 7860
short_description: 4-Agent Cross-Language Contract & Spec Conflict Auditor
---

# CrossCheck

> **Catch cross-file contradictions before you sign.**  
> A 4-Agent hybrid AI auditor that ingests mixed-language project bundles (`EN · 中文 · RU · ҚАЗ` — PDF, DOCX, CSV, `.zip`, notes, and source code), catches budget/currency, timeline, scope, and spec-vs-code clashes with **verbatim source citations**, and generates ready-to-send bilingual clarification emails and binding contract amendment addenda.

---

## Live 4-Agent Architecture

1. **Agent 1 — Multilingual Claim Extractor:** Global line-numbered chunking (`22,000` chars/chunk, zero silent tail truncation) extracts auditable claims with **verbatim native-language `original_quote`** + exact line/page locations.
2. **Agent 2 — Hybrid Contradiction Hunter:** Fuses Agent 1 claims, authority precedence (`Contract > SOW > Spec > Proposal/Code > Chat Notes`), and deterministic cross-currency/timeline normalization (`CNY/万元/¥`, `USD`, `EUR`, `KZT/теңге`, `RUB`) to catch numeric, semantic, and spec-vs-code contradictions plus missing/ambiguous clauses.
3. **Agent 3 — Risk Synthesis & Bilingual Drafter:** Produces a reconciled master spec, **English + Simplified Chinese** client clarification email, and formal **Contract Amendment Addendum (`补充协议`)**.
4. **Agent 4 — Deterministic Grounding & Scoring Gate:** Pure-Python Unicode verification checks every `original_quote` against the raw uploaded text to block hallucinations and compute a deterministic `0–100` risk score.

## Verified Multi-Bundle Benchmark (`scripts/run_benchmark.py`)

| Metric | Result |
| :--- | :--- |
| **Verbatim Quote Grounding** | **91 / 91 (100.0%)** |
| **Conflict Category Recall** | **93.8%** across 5 multilingual bundles |
| **Control False Positives** | **0** on aligned EN/ZH contract bundle |
| **Large-Doc Stress Test** | **64,622 chars** (EN MSA + ZH Annex + CSV) · `23/23` grounded in `25.1s` |

## Swappable Cloud or Local LLMs

Configured via `.env` (or live in the UI Settings drawer):

| Variable | Default | Options |
| :--- | :--- | :--- |
| `LLM_PROVIDER` | `gemini` | `gemini`, `groq`, `deepseek`, `openrouter`, `openai_compat`, `local` |
| `LLM_MODEL` | `gemini-4-hydrogen` | Any model supported by your provider |
| `LLM_API_KEY` | — | Provider API key (or `GEMINI_API_KEY`, `GROQ_API_KEY`, etc.) |
| `LLM_BASE_URL` | — | Optional custom OpenAI-compatible endpoint |

## Quick Start (Local)

```bash
cp .env.example .env   # add your free Gemini API key from https://aistudio.google.com/apikey
python -m venv .venv
.venv\Scripts\python.exe -m pip install -r requirements.txt
.venv\Scripts\python.exe -m uvicorn main:app --reload --port 8000
```

## Deploy to Cloud (Free Docker Tier)

- **Render (Free Docker Blueprint via `render.yaml`):**
  1. Connect `https://github.com/nKa1i/neural_docs` (`crosscheck` branch) as a **Blueprint** or **Docker Web Service** on [Render](https://render.com).
  2. Enter your `LLM_API_KEY` (Google AI Studio Gemini key) when prompted.
  3. Render builds `Dockerfile` automatically and verifies health at `/api/config`.

- **Railway (`railway.toml`):**
  1. Create a Railway project from the `crosscheck` branch.
  2. Set `LLM_PROVIDER=gemini`, `LLM_MODEL=gemini-4-hydrogen`, and `LLM_API_KEY`.

## Run Tests

```bash
.venv\Scripts\python.exe -m pytest -v
```
