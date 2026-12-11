# CrossCheck

> **Catch cross-language contract & spec contradictions before you sign.**  
> A 4-Agent hybrid AI auditor for mixed-language deal bundles (`EN · 中文 · RU · ҚАЗ` — PDF, DOCX, CSV, `.zip`, notes, and source code) with deterministic 5-currency FX checks, **100% verbatim source grounding**, interactive Source Inspector, and ready-to-send bilingual (`EN / 简体中文`) amendment addenda.

**Live Edge Demo (Cloudflare Workers + D1):** <https://crosscheckapp.me> *(Workers mirror: <https://crosscheck.nka1i.workers.dev>)*

---

## Core Architecture (4-Agent Hybrid Engine)

1. **Agent 1 — Multilingual Claim Extractor (LLM):** Splits large documents into `22,000`-character line-numbered chunks (`[1]..[N]`) with zero silent tail truncation, extracting auditable claims while preserving **verbatim original-language quotes** (`EN / 中文 / RU / ҚАЗ`) + exact line/page locations. Browser-side `pdf.js`, `mammoth.js`, and `JSZip` parse files locally; only image-only scanned PDFs call Gemini Multimodal OCR (`POST /api/ocr`).
2. **Agent 2 — Hybrid Contradiction Hunter (Deterministic Normalizer + LLM):** Fuses Agent 1 claims, explicit Document Authority Precedence (`P1 Contract > P5 Chat Notes`), **4 Domain Playbooks** (`general`, `software_sow`, `cross_border_procurement`, `freelance_brief`), **Custom Red-Line Policy Rules**, and deterministic cross-currency/timeline hints (`CNY/万元`, `USD`, `EUR`, `KZT/теңге`, `RUB`) to detect budget, timeline, scope, SLA, policy, and spec-vs-code conflicts.
3. **Agent 3 — Risk Synthesis & Bilingual Drafter (LLM):** Synthesizes a reconciled Unified Master Spec, ready-to-send **English + Simplified Chinese** clarification email, and formal **Contract Amendment Addendum (`补充协议`)**.
4. **Agent 4 — Deterministic Verbatim Grounding & Scoring Gate (Non-AI Code):** Mathematically verifies every cited `original_quote` directly against raw source text, computes a rule-based `0–100` Risk Score, and backs interactive **"Ask the Auditor"** Q&A (`POST /api/ask`), click-to-highlight **Source Inspector**, **1-click read-only Share Links** (`/?report=<id>`), and **PDF / CSV / DOCX** exports.

---

## Verified Benchmark & Test Suite

Reproduce via `python scripts/run_benchmark.py` (results stored in [`tests/fixtures/benchmark_latest.json`](tests/fixtures/benchmark_latest.json)):

| Metric | Verified Result |
| :--- | :--- |
| **Verbatim Quote Grounding** | **91 / 91 (100.0%)** across all 5 synthetic multilingual bundles |
| **Conflict Category Recall** | **93.8%** (`EN · 中文 · RU · ҚАЗ` + Python config + CSV) |
| **Aligned Control False Positives** | **0** on aligned EN/ZH contract control (`risk_score: 0`) |
| **Large Enterprise Stress Test** | **64,622 chars** (EN MSA + ZH Annex + CSV) · `23/23` verified in `25.1s` |
| **Automated Test Suite** | **123 / 123 `pytest` passing** (pipeline, FX normalizer, persistence, security) |

---

## China + Global BYOK & Defense-in-Depth Security

Configure providers live in the **LLM Provider Settings** drawer (or via `.env`):

- **China-Native BYOK Presets (No VPN):** DeepSeek (`deepseek-chat`), Alibaba Qwen / DashScope (`qwen-plus`), Zhipu GLM (`glm-4-flash`), SiliconFlow (`Qwen2.5-72B`).
- **Global & Offline BYOK Presets:** Google Gemini, GroqCloud, OpenRouter, Custom OpenAI-Compatible HTTPS, and local LM Studio / Ollama (FastAPI backend).
- **Quota & Abuse Protection:** Cloudflare D1 enforces durable daily demo caps on shared host keys (`2` audits & `5` Q&As / day per hashed session/IP; `40` global/day), while users supplying their own API key (`X-LLM-Api-Key`) run **unlimited** with zero server key storage or cross-provider key leakage.
- **Security Hardening:** EN/ZH/RU/KK + invisible-Unicode prompt-injection scanning (`<untrusted_document>` / `<user_question>` fencing), HTTPS SSRF validation blocking internal/metadata IPs, `[REDACTED_KEY]` output scrubbing, read-only share isolation, and `X-Frame-Options: DENY` / `X-Content-Type-Options: nosniff`.

---

## Project Structure

```text
neural_docs/
├── app/
│   ├── api/routes.py               # FastAPI endpoints (audit SSE, OCR, Ask, share, export, feedback)
│   ├── frontend/
│   │   ├── index.html              # Single-page audit UI, Source Inspector, Playbooks, BYOK drawer
│   │   └── _headers                # Cloudflare static asset security headers
│   ├── models/audit.py             # Pydantic v2 schemas for 4-agent pipeline & findings
│   ├── services/
│   │   ├── audit_pipeline.py       # 4-Agent hybrid orchestrator + playbooks + addendum + Ask Q&A
│   │   ├── normalizer.py           # Deterministic 5-currency FX, timeline, & quote verifier
│   │   ├── llm_client.py           # Multi-provider client (Gemini + 8 OpenAI-compat + local)
│   │   ├── security.py             # EN/ZH/RU/KK prompt-injection & invisible-Unicode scanner
│   │   ├── sanitizer.py            # API-key & secret output redaction
│   │   └── export_service.py       # Executive PDF & DOCX report generation
│   └── utils/                      # PDF/DOCX/ZIP parsers & project name extractor
├── worker/
│   ├── index.js                    # Cloudflare Workers edge parity runtime + D1 persistence/quotas
│   └── fixtures.json               # Bundled synthetic multilingual demo cases
├── migrations/
│   ├── 0001_crosscheck_d1.sql      # D1 tables: audits, feedback
│   └── 0002_usage_and_guards.sql   # D1 table: usage_events (daily demo quotas)
├── scripts/run_benchmark.py        # Reproducible 5-bundle benchmark harness
├── tests/
│   ├── fixtures/crosscheck_bundles/# 5 original synthetic multilingual test bundles (EN/ZH/RU/KK)
│   └── test_*.py                   # 123 automated pytest tests
├── wrangler.jsonc                  # Cloudflare Workers + D1 configuration
├── Dockerfile                      # Self-hosted / container deployment
├── main.py                         # FastAPI entrypoint
└── requirements.txt                # Python dependencies
```

---

## Quick Start

### Option 1 — Local Python Backend (FastAPI)

```bash
cp .env.example .env   # Add your Gemini / DeepSeek / Qwen / Groq API key (or use Local Ollama)
python -m venv .venv
.venv\Scripts\python.exe -m pip install -r requirements.txt
.venv\Scripts\python.exe -m uvicorn main:app --reload --port 8000
```

### Option 2 — Cloudflare Workers + D1 Edge Deployment

```bash
npx wrangler d1 migrations apply crosscheck-db --remote
npx wrangler deploy
```

### Run Verification Tests

```bash
.venv\Scripts\python.exe -m pytest -v
node --check worker/index.js
```
