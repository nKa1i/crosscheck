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
