"""
Tests for CrossCheck source attribution and deterministic verbatim quote grounding.

Verifies that Agent 1 prompts/schemas require exact line/page locations and native-language
verbatim quotes, and that Agent 4's deterministic verifier accurately grounds EN/ZH/RU/KK
clauses while rejecting ungrounded hallucinations.
"""
from app.models.audit import EvidenceItem, SpecFact
from app.services.audit_pipeline import AGENT1_SYSTEM, ExtractedClaim
from app.services.normalizer import verify_quote_in_source


def test_extracted_claim_schema_requires_verbatim_quote_and_location():
    schema = ExtractedClaim.model_json_schema()
    props = schema["properties"]
    assert "original_quote" in props
    assert "english_summary" in props
    assert "location" in props
    assert "original_quote" in schema.get("required", [])


def test_evidence_item_schema_carries_location_and_verification_flag():
    schema = EvidenceItem.model_json_schema()
    props = schema["properties"]
    assert "file" in props
    assert "location" in props
    assert "original_quote" in props
    assert "verified_in_source" in props


def test_agent1_prompt_enforces_verbatim_quote_and_line_citations():
    lower = AGENT1_SYSTEM.lower()
    assert "verbatim" in lower
    assert "never translate" in lower
    assert "line" in lower and "page" in lower


def test_spec_fact_schema_carries_source_file_and_location():
    schema = SpecFact.model_json_schema()
    props = schema["properties"]
    assert "source" in props
    assert "source_line" in props
    assert "original_quote" in props


def test_verify_quote_in_source_exact_english_match():
    src = "[7] Total contract value: $55,000 USD fixed price.\n[8] Payment milestones: 30/40/30."
    assert verify_quote_in_source("Total contract value: $55,000 USD fixed price.", src) is True


def test_verify_quote_in_source_chinese_verbatim_match():
    src = "[7] 项目总预算为50万元人民币（含税）。签约后支付50%首付款，上线验收后支付50%尾款。"
    assert verify_quote_in_source("项目总预算为50万元人民币（含税）。", src) is True


def test_verify_quote_in_source_kazakh_and_russian_match():
    src = "[4] Жобаның жалпы бюджеті 30 000 000 теңге көлемінде жоспарланған.\n[5] Срок сдачи: 5 месяцев."
    assert verify_quote_in_source("Жобаның жалпы бюджеті 30 000 000 теңге", src) is True
    assert verify_quote_in_source("Срок сдачи: 5 месяцев.", src) is True


def test_verify_quote_in_source_normalizes_whitespace_and_punctuation():
    src = "[11] Project duration:   4 months from kickoff; launch deadline: 2026-08-31."
    assert verify_quote_in_source("project duration: 4 months from kickoff; launch deadline: 2026-08-31", src) is True


def test_verify_quote_in_source_rejects_hallucinated_quote():
    src = "[7] Total contract value: $55,000 USD fixed price."
    assert verify_quote_in_source("Total contract value: $120,000 EUR unlimited scope.", src) is False


def test_verify_quote_in_source_rejects_empty_quote():
    src = "[1] Master Services Agreement"
    assert verify_quote_in_source("", src) is False
    assert verify_quote_in_source("   ", src) is False
