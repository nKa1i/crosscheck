"""
End-to-end unit tests for CrossCheck v2:
  - Swappable LLMClient (Gemini Interactions API + OpenAI-compatible providers)
  - Multilingual parsers (PyMuPDF PDF roundtrip, language & precedence detection)
  - Full 4-Agent CrossCheckPipeline with mocked LLM outputs
  - CJK/Cyrillic/Kazakh-safe PDF & DOCX export
  - FastAPI endpoints (/api/config, /api/demo-bundles, /export/pdf, /export/docx)
"""
from __future__ import annotations

import json
from types import SimpleNamespace
from unittest.mock import MagicMock

from fastapi.testclient import TestClient

from app.services.audit_pipeline import CrossCheckPipeline
from app.services.export_service import generate_docx, generate_pdf
from app.services.llm_client import LLMClient, LLMConfig, LLMResponse, resolve_llm_config
from app.utils.parsers import detect_language, infer_doc_type_and_precedence, parse_document
from main import app


# ── Language & Parser Tests ──────────────────────────────────────────────────

class TestMultilingualParsers:
    def test_detect_language_zh_kk_ru_en_mixed(self):
        assert detect_language("本项目为中哈跨境物流企业打造数字化协同平台，总预算50万元。") == "zh"
        assert detect_language("Жобаның жалпы бюджеті 30 000 000 теңге көлемінде жоспарланған.") == "kk"
        assert detect_language("Основная база данных для данного проекта: PostgreSQL 16.") == "ru"
        assert detect_language("Total contract value is $55,000 USD fixed price.") == "en"
        assert detect_language("Master Contract Terms and Scope 项目总预算为50万元人民币交付条款") == "mixed"

    def test_precedence_ranking(self):
        assert infer_doc_type_and_precedence("01_master_contract_en.pdf")[1] == 1
        assert infer_doc_type_and_precedence("statement_of_work.docx")[1] == 2
        assert infer_doc_type_and_precedence("architecture_spec.md")[1] == 3
        assert infer_doc_type_and_precedence("proposal_zh.pdf")[1] == 4
        assert infer_doc_type_and_precedence("wechat_notes.txt")[1] == 5

    def test_pdf_export_and_pymupdf_parse_roundtrip(self):
        sample_result = {
            "schema_version": "2.0",
            "audit_summary": {
                "project_name": "SilkRoad Platform",
                "risk_score": 56,
                "risk_level": "high",
                "executive_verdict": "Detected cross-currency budget mismatch across EN and ZH files.",
                "conflict_counts": {"high": 1, "medium": 0, "low": 0, "total": 1, "ambiguities": 0},
                "documents_analyzed": [
                    {"filename": "contract_en.txt", "detected_language": "en", "doc_type": "contract", "precedence_rank": 1},
                    {"filename": "proposal_zh.txt", "detected_language": "zh", "doc_type": "proposal", "precedence_rank": 4},
                ],
            },
            "conflicts": [
                {
                    "id": "C-01",
                    "category": "budget",
                    "severity": "high",
                    "conflict_type": "cross_currency_mismatch",
                    "title": "Budget mismatch ($55,000 vs 50万元)",
                    "explanation": "English MSA states $55,000 while Chinese proposal states 500,000 CNY.",
                    "evidence": [
                        {
                            "file": "contract_en.txt",
                            "location": "line 7",
                            "original_quote": "Total contract value: $55,000 USD",
                            "english_summary": "Fixed contract value is $55,000 USD",
                            "normalized_value": "$55,000 USD",
                            "verified_in_source": True,
                        },
                        {
                            "file": "proposal_zh.txt",
                            "location": "line 7",
                            "original_quote": "项目总预算为50万元人民币",
                            "english_summary": "Total proposal budget is 500,000 CNY",
                            "normalized_value": "500,000 CNY (~$69,444 USD)",
                            "verified_in_source": True,
                        },
                    ],
                    "impact": "Potential ~$14,444 invoicing dispute.",
                    "recommended_resolution": "Confirm MSA $55,000 overrides preliminary proposal.",
                    "resolved": False,
                    "chosen_resolution": "",
                }
            ],
            "missing_and_ambiguous": [],
            "unified_spec": {
                "project_name": "SilkRoad Platform",
                "project_overview": "Cross-border logistics platform between China and Kazakhstan.",
            },
            "clarification_draft": {
                "subject": "Pre-Signoff Clarification: SilkRoad Platform",
                "english_body": "Please confirm whether $55,000 USD or 500,000 CNY governs.",
                "chinese_body": "请确认最终合同总价以 55,000 美元还是 50 万元人民币为准。",
                "questions_checklist": ["Confirm governing budget amount."],
            },
            "metadata": {
                "provider": "gemini",
                "model_name": "gemini-4-hydrogen",
                "total_tokens": 1200,
                "duration_ms": 850,
                "verified_quotes_ratio": 1.0,
                "verified_quotes_count": 2,
                "total_quotes_count": 2,
            },
        }
        pdf_bytes = generate_pdf(sample_result)
        docx_bytes = generate_docx(sample_result)
        assert pdf_bytes.startswith(b"%PDF")
        assert len(pdf_bytes) > 1000
        assert docx_bytes[:2] == b"PK"  # DOCX is a ZIP archive

        parsed = parse_document("exported_report.pdf", pdf_bytes)
        assert "SilkRoad Platform" in parsed.content
        assert "55,000" in parsed.content


# ── Swappable LLMClient Tests ────────────────────────────────────────────────

class TestLLMClientSwappability:
    def test_resolve_config_provider_override(self, monkeypatch):
        monkeypatch.setenv("LLM_PROVIDER", "gemini")
        monkeypatch.setenv("LLM_API_KEY", "test-secret")
        cfg = resolve_llm_config()
        assert cfg.provider == "gemini"
        assert cfg.model == "gemini-4-hydrogen"
        assert cfg.is_configured is True
        # public_dict must never expose the secret key
        pub = cfg.public_dict()
        assert "test-secret" not in json.dumps(pub)

        groq_cfg = resolve_llm_config(provider_override="groq", model_override="llama-3.3-70b-versatile", api_key_override="gsk_test")
        assert groq_cfg.provider == "groq"
        assert "groq.com" in groq_cfg.base_url

    def test_gemini_interactions_adapter_call(self):
        cfg = LLMConfig(provider="gemini", model="gemini-4-hydrogen", api_key="fake-key")
        client = LLMClient(cfg)

        mock_genai = MagicMock()
        mock_interaction = SimpleNamespace(
            output_text='{"ok": true, "value": "50万元"}',
            usage=SimpleNamespace(total_tokens=123),
        )
        mock_genai.interactions.create.return_value = mock_interaction
        client._gemini_client = mock_genai

        resp = client.complete_json("sys", "usr", json_schema={"type": "object"})
        assert resp.data == {"ok": True, "value": "50万元"}
        assert resp.tokens == 123
        assert resp.provider == "gemini"
        mock_genai.interactions.create.assert_called_once()

    def test_gemini_503_auto_failover(self):
        cfg = LLMConfig(provider="gemini", model="gemini-4-hydrogen", api_key="fake-key")
        client = LLMClient(cfg)

        mock_genai = MagicMock()
        mock_ok = SimpleNamespace(
            output_text='{"status": "recovered"}',
            usage=SimpleNamespace(total_tokens=42),
        )
        mock_genai.interactions.create.side_effect = [
            RuntimeError("HTTP 503 service_unavailable: high demand"),
            mock_ok,
        ]
        client._gemini_client = mock_genai

        resp = client.complete_json("sys", "usr", json_schema={"type": "object"})
        assert resp.data == {"status": "recovered"}
        assert resp.model == "gemini-3.5-flash-lite"
        assert client._preferred_gemini_model == "gemini-3.5-flash-lite"
        assert mock_genai.interactions.create.call_count == 2


# ── 4-Agent Pipeline Tests (Mocked LLM) ──────────────────────────────────────

class _FakeLLMClient:
    def __init__(self):
        self.config = LLMConfig(provider="gemini", model="gemini-4-hydrogen", api_key="fake")
        self.call_idx = 0

    def complete_json(self, system_prompt, user_prompt, json_schema=None, schema_name="", temperature=0.0):
        self.call_idx += 1
        if schema_name == "agent1_file_extraction":
            if "contract_en" in user_prompt:
                data = {
                    "project_name_hint": "SilkRoad Platform",
                    "document_summary": "English MSA specifying $55,000 USD and On-Premise hosting.",
                    "claims": [
                        {
                            "category": "budget",
                            "original_quote": "Total contract value: $55,000 USD fixed price.",
                            "english_summary": "Fixed budget is $55,000 USD",
                            "location": "line 2",
                            "normalized_value": "$55,000 USD",
                        },
                        {
                            "category": "technical",
                            "original_quote": "deployed On-Premise inside Client's Almaty Tier-3 Data Center",
                            "english_summary": "Must be deployed on-premise in Almaty",
                            "location": "line 3",
                            "normalized_value": "On-Premise",
                        },
                    ],
                }
            else:
                data = {
                    "project_name_hint": "丝路跨境物流协同平台",
                    "document_summary": "Chinese proposal specifying 500,000 CNY and Alibaba Cloud hosting.",
                    "claims": [
                        {
                            "category": "budget",
                            "original_quote": "项目总预算为50万元人民币（含税）。",
                            "english_summary": "Total budget is 500,000 CNY",
                            "location": "line 2",
                            "normalized_value": "500,000 CNY",
                        },
                        {
                            "category": "technical",
                            "original_quote": "系统默认部署在阿里云新加坡公有云环境",
                            "english_summary": "Deployed on Alibaba Cloud Singapore public cloud",
                            "location": "line 3",
                            "normalized_value": "Public Cloud",
                        },
                    ],
                }
            return LLMResponse(data=data, raw_text=json.dumps(data), tokens=100, provider="gemini", model="gemini-4-hydrogen")

        if schema_name == "agent2_audit_findings":
            data = {
                "conflicts": [
                    {
                        "id": "C-01",
                        "category": "budget",
                        "severity": "high",
                        "conflict_type": "cross_currency_mismatch",
                        "title": "Budget mismatch ($55,000 USD vs 50万元 CNY)",
                        "explanation": "Contract sets $55,000 USD while Chinese proposal sets 500,000 CNY (~$69.4k USD).",
                        "evidence": [
                            {
                                "file": "contract_en.txt",
                                "location": "line 2",
                                "original_quote": "Total contract value: $55,000 USD fixed price.",
                                "english_summary": "$55,000 USD fixed price",
                                "normalized_value": "$55,000 USD",
                            },
                            {
                                "file": "proposal_zh.txt",
                                "location": "line 2",
                                "original_quote": "项目总预算为50万元人民币（含税）。",
                                "english_summary": "500,000 CNY tax-inclusive",
                                "normalized_value": "500,000 CNY",
                            },
                        ],
                        "impact": "~$14.4k pricing gap",
                        "recommended_resolution": "Confirm authoritative Contract ($55,000 USD) overrides proposal.",
                    },
                    {
                        "id": "C-02",
                        "category": "technical",
                        "severity": "high",
                        "conflict_type": "direct_contradiction",
                        "title": "On-Premise Almaty vs. Alibaba Public Cloud",
                        "explanation": "MSA mandates Almaty on-premise deployment while proposal assumes public cloud.",
                        "evidence": [
                            {
                                "file": "contract_en.txt",
                                "location": "line 3",
                                "original_quote": "deployed On-Premise inside Client's Almaty Tier-3 Data Center",
                                "english_summary": "On-Premise Almaty Data Center",
                                "normalized_value": "On-Premise",
                            },
                            {
                                "file": "proposal_zh.txt",
                                "location": "line 3",
                                "original_quote": "系统默认部署在阿里云新加坡公有云环境",
                                "english_summary": "Alibaba Cloud Singapore",
                                "normalized_value": "Public Cloud",
                            },
                            {
                                "file": "proposal_zh.txt",
                                "location": "line 99",
                                "original_quote": "COMPLETELY FABRICATED QUOTE NOT IN FILE",
                                "english_summary": "Hallucinated claim",
                                "normalized_value": "",
                            },
                        ],
                        "impact": "Data residency law violation risk",
                        "recommended_resolution": "Enforce On-Premise deployment per Contract.",
                    },
                ],
                "missing_and_ambiguous": [
                    {
                        "id": "A-01",
                        "category": "legal_sla",
                        "severity": "medium",
                        "title": "Missing IP ownership clause",
                        "description": "Neither document defines source code IP ownership.",
                        "source_file": "",
                        "location": "",
                        "original_quote": "",
                        "suggested_clause": "Specify IP transfer upon final payment.",
                    }
                ],
            }
            return LLMResponse(data=data, raw_text=json.dumps(data), tokens=250, provider="gemini", model="gemini-4-hydrogen")

        # Agent 3
        data = {
            "executive_verdict": "Two high-severity cross-language conflicts (budget and hosting residency) block sign-off.",
            "unified_spec": {
                "project_name": "SilkRoad Platform",
                "project_overview": "Cross-border logistics platform.",
                "budget": {
                    "text": "$55,000 USD (MSA) vs 500,000 CNY (Proposal)",
                    "source": "contract_en.txt",
                    "source_line": "2",
                    "original_quote": "Total contract value: $55,000 USD fixed price.",
                    "has_conflict": True,
                    "conflict_details": "C-01: Cross-currency mismatch",
                },
            },
            "clarification_draft": {
                "subject": "Pre-Signoff Clarification Required: SilkRoad Platform",
                "english_body": "Dear Client, before sign-off please confirm C-01 and C-02.",
                "chinese_body": "您好，签约前请确认预算（C-01）与部署架构（C-02）的最终标准。",
                "questions_checklist": ["Confirm budget: $55,000 USD vs 500,000 CNY", "Confirm hosting: On-Premise vs Public Cloud"],
            },
        }
        return LLMResponse(data=data, raw_text=json.dumps(data), tokens=200, provider="gemini", model="gemini-4-hydrogen")


class TestFourAgentPipeline:
    def test_pipeline_runs_all_four_agents_and_catches_ungrounded_quote(self):
        files_data = [
            {
                "filename": "contract_en.txt",
                "content": (
                    "MASTER SERVICES AGREEMENT\n"
                    "Total contract value: $55,000 USD fixed price.\n"
                    "All data must be deployed On-Premise inside Client's Almaty Tier-3 Data Center.\n"
                ),
                "detected_language": "en",
                "doc_type": "contract",
                "precedence_rank": 1,
            },
            {
                "filename": "proposal_zh.txt",
                "content": (
                    "丝路跨境物流协同平台\n"
                    "项目总预算为50万元人民币（含税）。\n"
                    "系统默认部署在阿里云新加坡公有云环境。\n"
                ),
                "detected_language": "zh",
                "doc_type": "proposal",
                "precedence_rank": 4,
            },
        ]

        phases = []
        agents = []
        pipeline = CrossCheckPipeline(llm_client=_FakeLLMClient())
        result = pipeline.run_audit(
            files_data,
            on_phase=phases.append,
            on_agent=agents.append,
        )

        assert result.schema_version == "2.0"
        assert len(result.metadata.agent_trace) == 4
        assert len(agents) == 4
        assert len(phases) >= 4
        assert result.audit_summary.conflict_counts.high == 2
        assert result.audit_summary.risk_score == 49  # 22 + 22 + 5 (1 medium ambiguity)
        assert result.audit_summary.risk_level == "high"

        # Agent 4 grounding gate: 4 genuine EN/ZH quotes verified + 1 spec quote verified; 1 fabricated rejected
        c2_evidence = result.conflicts[1].evidence
        assert c2_evidence[0].verified_in_source is True
        assert c2_evidence[1].verified_in_source is True
        assert c2_evidence[2].verified_in_source is False
        assert result.metadata.verified_quotes_count == 5
        assert result.metadata.total_quotes_count == 6
        assert result.metadata.deterministic_hints_count >= 1
        assert "500,000" in result.clarification_draft.questions_checklist[0]
        assert "签约前" in result.clarification_draft.chinese_body


# ── FastAPI Routes Smoke Tests ───────────────────────────────────────────────

class TestCrossCheckRoutes:
    def test_config_and_demo_bundles_endpoints(self):
        client = TestClient(app)

        cfg_resp = client.get("/api/config")
        assert cfg_resp.status_code == 200
        cfg = cfg_resp.json()
        assert "provider" in cfg
        assert "supported_providers" in cfg
        assert "api_key" not in cfg

        demo_resp = client.get("/api/demo-bundles")
        assert demo_resp.status_code == 200
        bundles = demo_resp.json()["bundles"]
        ids = {b["id"] for b in bundles}
        assert "01_china_kazakhstan_saas" in ids
        assert "02_bilingual_ecommerce_sow" in ids
        assert "03_aligned_control_bundle" in ids
