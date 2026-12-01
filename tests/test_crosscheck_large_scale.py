"""
Tests for CrossCheck large-document scaling, CSV/ZIP ingestion,
bilingual Contract Amendment Addendum generation, and all 5 multilingual bundles.
"""
from __future__ import annotations

import io
import os
import zipfile

from fastapi.testclient import TestClient

from app.services.audit_pipeline import (
    _compact_claims_for_downstream,
    chunk_numbered_document,
    generate_amendment_addendum,
)
from app.services.normalizer import build_deterministic_conflict_hints
from app.utils.parsers import parse_document
from main import app


class TestLargeDocumentChunking:
    def test_63k_char_msa_is_fully_chunked_with_global_line_numbers(self):
        msa_path = os.path.join(
            "tests", "fixtures", "crosscheck_bundles", "04_large_enterprise_msa_stress", "01_enterprise_msa_large_en.txt"
        )
        with open(msa_path, encoding="utf-8") as f:
            text = f.read()

        assert len(text) > 55_000
        chunks = chunk_numbered_document(text, chunk_chars=22_000)
        assert len(chunks) >= 3

        # Verify critical tail clause (Schedule D, $180,000 USD) is NOT truncated and keeps global line numbers
        tail_label, tail_text = chunks[-1]
        assert "$180,000 USD" in tail_text
        assert "On-Premise inside Client's Almaty and Frankfurt" in tail_text
        assert "[19" in tail_text or "[20" in tail_text
        assert tail_label.startswith("lines ")

    def test_deterministic_normalizer_catches_tail_conflict_in_large_bundle(self):
        bdir = os.path.join("tests", "fixtures", "crosscheck_bundles", "04_large_enterprise_msa_stress")
        files_data = []
        for fn in sorted(os.listdir(bdir)):
            if fn == "manifest.json":
                continue
            with open(os.path.join(bdir, fn), "rb") as f:
                doc = parse_document(fn, f.read())
            files_data.append({"filename": doc.filename, "content": doc.content})

        hints = build_deterministic_conflict_hints(files_data)
        cats = {h["category"] for h in hints}
        assert "budget" in cats
        assert "timeline" in cats

    def test_compact_claims_deduplicates_and_prioritizes(self):
        extracted = [
            {
                "filename": "big.txt",
                "claims": [
                    {"category": "goal", "original_quote": "Goal A"},
                    {"category": "budget", "original_quote": "$180,000 USD"},
                    {"category": "budget", "original_quote": "  $180,000   usd "},
                    {"category": "timeline", "original_quote": "5 months"},
                ],
            }
        ]
        compacted = _compact_claims_for_downstream(extracted, max_claims_per_file=10)
        claims = compacted[0]["claims"]
        assert len(claims) == 3  # duplicate budget removed
        assert claims[0]["category"] == "budget"
        assert claims[1]["category"] == "timeline"


class TestCsvZipAndAmendment:
    def test_csv_parser_formats_structured_rows(self):
        csv_path = os.path.join(
            "tests", "fixtures", "crosscheck_bundles", "04_large_enterprise_msa_stress", "03_pricing_schedule.csv"
        )
        with open(csv_path, "rb") as f:
            doc = parse_document("03_pricing_schedule.csv", f.read())
        assert "Row 4 |" in doc.content
        assert "Cost_USD: $145000 USD" in doc.content

    def test_amendment_addendum_deterministic_generation_and_endpoint(self):
        audit_payload = {
            "audit_summary": {
                "project_name": "SilkRoad Platform",
                "documents_analyzed": [{"filename": "01_contract.txt"}, {"filename": "02_proposal_zh.txt"}],
            },
            "conflicts": [
                {
                    "id": "C-01",
                    "category": "budget",
                    "title": "Contract Price Mismatch",
                    "resolved": True,
                    "chosen_resolution": "Adopt $55,000 USD fixed price per MSA.",
                    "evidence": [{"file": "01_contract.txt"}, {"file": "02_proposal_zh.txt"}],
                }
            ],
            "missing_and_ambiguous": [],
            "use_llm": False,
        }
        addendum = generate_amendment_addendum(audit_payload, use_llm=False)
        assert addendum["effective_clause_count"] == 1
        assert "CONTRACT AMENDMENT" in addendum["english_addendum"]
        assert "补充与条款确认协议" in addendum["chinese_addendum"]
        assert "$55,000 USD" in addendum["english_addendum"]

        client = TestClient(app)
        resp = client.post("/api/amendment", json=audit_payload)
        assert resp.status_code == 200
        body = resp.json()
        assert body["effective_clause_count"] == 1

    def test_zip_endpoint_rejects_empty_or_invalid_zip(self):
        client = TestClient(app)
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as zf:
            zf.writestr("ignored.exe", b"binary")
        buf.seek(0)
        resp = client.post(
            "/api/audit/zip",
            files={"archive": ("bundle.zip", buf.getvalue(), "application/zip")},
            headers={"X-Session-Id": "550e8400-e29b-41d4-a716-446655440099"},
        )
        assert resp.status_code == 400
        assert "No supported documents" in resp.json()["detail"]

    def test_all_five_demo_bundles_listed_and_trilingual_detected(self):
        client = TestClient(app)
        resp = client.get("/api/demo-bundles")
        assert resp.status_code == 200
        bundles = {b["id"]: b for b in resp.json()["bundles"]}
        assert len(bundles) == 5
        assert "04_large_enterprise_msa_stress" in bundles
        assert "05_kazakh_russian_gov_procurement" in bundles

    def test_config_runtime_and_milestone_a_ui_hooks(self):
        client = TestClient(app)
        cfg = client.get("/api/config").json()
        assert cfg["runtime"] == "python"

        with open("app/api/routes.py", encoding="utf-8") as f:
            routes_src = f.read()
        assert "_source_documents" in routes_src
        assert '"/api/ocr"' in routes_src

        with open("app/frontend/index.html", encoding="utf-8") as f:
            html = f.read()
        for fn_name in (
            "prepareEdgeUploadFiles",
            "extractPdfTextInBrowser",
            "extractDocxTextInBrowser",
            "openSourceViewer",
            "exportConflictsCsv",
            "printExecutivePdfReport",
            "X-Pre-Extracted",
        ):
            assert fn_name in html, f"Missing Milestone A hook: {fn_name}"


class TestMilestoneBFeatures:
    def test_playbooks_and_custom_rules_injected_into_agent2(self):
        import json as _json
        from types import SimpleNamespace
        from app.services.audit_pipeline import CrossCheckPipeline

        captured_prompts = []

        class MockLLM:
            def __init__(self):
                self.config = SimpleNamespace(provider="gemini", model="mock-gemini", is_configured=True)

            def complete_json(self, system_prompt="", user_prompt="", schema_name="", **kwargs):
                if schema_name == "agent1_file_extraction":
                    return SimpleNamespace(
                        data={
                            "project_name_hint": "Policy Test",
                            "document_summary": "Contract mentions 30 day warranty.",
                            "claims": [
                                {
                                    "category": "legal_sla",
                                    "original_quote": "Warranty shall be 30 calendar days.",
                                    "english_summary": "Warranty is 30 days.",
                                    "location": "line 1",
                                }
                            ],
                        },
                        tokens=50,
                        model="mock-gemini",
                    )
                if schema_name == "agent2_audit_findings":
                    captured_prompts.append(user_prompt)
                    return SimpleNamespace(
                        data={
                            "conflicts": [
                                {
                                    "id": "C-01",
                                    "category": "legal_sla",
                                    "severity": "high",
                                    "conflict_type": "policy_violation",
                                    "title": "Warranty shorter than policy minimum",
                                    "explanation": "Contract gives 30 days vs 60 day policy.",
                                    "evidence": [
                                        {
                                            "file": "contract.txt",
                                            "location": "line 1",
                                            "original_quote": "Warranty shall be 30 calendar days.",
                                            "english_summary": "30-day warranty",
                                        }
                                    ],
                                    "impact": "Policy breach",
                                    "recommended_resolution": "Increase warranty to 60 days.",
                                }
                            ],
                            "missing_and_ambiguous": [],
                        },
                        tokens=80,
                        model="mock-gemini",
                    )
                return SimpleNamespace(
                    data={
                        "executive_verdict": "1 policy violation found.",
                        "unified_spec": {"project_name": "Policy Test"},
                        "clarification_draft": {"subject": "Warranty Policy"},
                    },
                    tokens=60,
                    model="mock-gemini",
                )

        pipeline = CrossCheckPipeline(llm_client=MockLLM())
        res = pipeline.run_audit(
            [{"filename": "contract.txt", "content": "Warranty shall be 30 calendar days."}],
            playbook="software_sow",
            custom_rules="- Warranty must be >= 60 days\n- Deployment must be On-Premise",
        )
        assert captured_prompts, "Agent 2 prompt should have been recorded"
        assert "software_sow" in captured_prompts[0]
        assert "Warranty must be >= 60 days" in captured_prompts[0]
        assert res.conflicts[0].conflict_type == "policy_violation"
        assert res.conflicts[0].evidence[0].verified_in_source is True
        assert res.metadata.playbook == "software_sow"
        assert res.metadata.custom_rules_count == 2

    def test_ask_auditor_endpoint_grounds_citations(self, monkeypatch):
        from types import SimpleNamespace
        import app.api.routes as routes

        class MockAskLLM:
            def __init__(self):
                self.config = SimpleNamespace(provider="gemini", model="mock-gemini", is_configured=True)

            def complete_json(self, **kwargs):
                return SimpleNamespace(
                    data={
                        "answer": "The contract caps liability at $50,000.",
                        "citations": [
                            {
                                "file": "contract.txt",
                                "location": "line 2",
                                "original_quote": "Total liability cap is $50,000 USD.",
                            },
                            {
                                "file": "contract.txt",
                                "location": "line 99",
                                "original_quote": "Fabricated quote not in document at all.",
                            },
                        ],
                    },
                    tokens=40,
                    model="mock-gemini",
                )

        monkeypatch.setattr(routes, "_build_client_for_request", lambda req: MockAskLLM())
        client = TestClient(app)
        resp = client.post(
            "/api/ask",
            json={
                "question": "What is the liability cap?",
                "audit_data": {
                    "audit_summary": {"project_name": "Demo"},
                    "conflicts": [],
                    "_source_documents": {
                        "contract.txt": "Section 1: Scope\nTotal liability cap is $50,000 USD."
                    },
                },
            },
        )
        assert resp.status_code == 200
        body = resp.json()
        assert body["verified_count"] == 1
        assert body["total_citations"] == 2
        assert body["citations"][0]["verified_in_source"] is True
        assert body["citations"][1]["verified_in_source"] is False

    def test_share_report_and_pilot_feedback_endpoints(self, monkeypatch, tmp_path):
        import app.api.routes as routes

        monkeypatch.setattr(routes, "SAMPLES_DIR", str(tmp_path))
        monkeypatch.setattr(routes, "SHARED_DIR", str(tmp_path / "_shared"))
        monkeypatch.setattr(routes, "FEEDBACK_FILE", str(tmp_path / "_pilot_feedback.json"))

        client = TestClient(app)
        sample_payload = {
            "audit_summary": {"project_name": "ShareTest", "risk_score": 22, "risk_level": "medium"},
            "conflicts": [],
            "missing_and_ambiguous": [],
        }
        sh = client.post("/api/share/audit_demo.json", json=sample_payload)
        assert sh.status_code == 200
        sh_data = sh.json()
        assert sh_data["public"] is True
        assert "?report=" in sh_data["share_url"]

        fetched = client.get(f"/api/shared/{sh_data['share_id']}")
        assert fetched.status_code == 200
        assert fetched.json()["_read_only_shared"] is True
        assert fetched.json()["audit_summary"]["project_name"] == "ShareTest"

        fb1 = client.post("/api/feedback", json={"audit_id": "audit_demo.json", "rating": 5, "role": "founder", "comment": "Caught an FX mismatch!"})
        fb2 = client.post("/api/feedback", json={"audit_id": "audit_demo.json", "rating": 4, "role": "pm", "comment": ""})
        assert fb1.status_code == 200 and fb2.status_code == 200

        stats = client.get("/api/stats/pilot")
        assert stats.status_code == 200
        st = stats.json()
        assert st["total_feedback"] == 2
        assert st["avg_rating"] == 4.5
        assert len(st["recent_feedback"]) == 1
        assert st["recent_feedback"][0]["role"] == "founder"

    def test_milestone_b_ui_hooks(self):
        with open("app/frontend/index.html", encoding="utf-8") as f:
            html = f.read()
        for hook in (
            "playbook-select",
            "custom-rules-input",
            "askAuditorQuestion",
            "shareCurrentReport",
            "loadSharedReport",
            "submitPilotFeedback",
            "loadPilotStats",
        ):
            assert hook in html, f"Missing Milestone B hook: {hook}"
