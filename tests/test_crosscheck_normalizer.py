"""
Unit tests for CrossCheck deterministic normalizer & verbatim quote grounding
across English, Chinese (CJK), Russian, and Kazakh documents.
"""
import os
import pytest

from app.services.normalizer import (
    build_deterministic_conflict_hints,
    extract_date_mentions,
    extract_duration_mentions,
    extract_money_mentions,
    verify_quote_in_source,
)


class TestCurrencyNormalizer:
    def test_chinese_wanyuan_and_yuan(self):
        text = "项目总预算为50万元人民币，二期另计¥150,000。"
        ms = extract_money_mentions("proposal_zh.txt", text)
        amounts = {int(m.amount) for m in ms}
        assert 500_000 in amounts
        assert 150_000 in amounts
        assert all(m.currency == "CNY" for m in ms)

    def test_kazakh_tenge_and_usd_and_rub(self):
        text = (
            "Бюджет: 30 000 000 теңге\n"
            "Contract total: $55,000 USD\n"
            "Смета: 2.5 млн руб.\n"
        )
        ms = extract_money_mentions("mixed.txt", text)
        by_curr = {m.currency: m.amount for m in ms}
        assert by_curr["KZT"] == pytest.approx(30_000_000)
        assert by_curr["USD"] == pytest.approx(55_000)
        assert by_curr["RUB"] == pytest.approx(2_500_000)

    def test_cross_currency_mismatch_detected(self):
        files = [
            {"filename": "contract_en.txt", "content": "Total contract value: $55,000 USD."},
            {"filename": "proposal_zh.txt", "content": "项目总预算为50万元人民币。"},
        ]
        hints = build_deterministic_conflict_hints(files)
        budget_hints = [h for h in hints if h["category"] == "budget"]
        assert len(budget_hints) == 1
        assert budget_hints[0]["conflict_type"] == "cross_currency_mismatch"

    def test_aligned_cross_currency_no_false_positive(self):
        """$40,000 USD and ¥288,000 CNY (~$40,000 at 7.2) should NOT flag a conflict."""
        files = [
            {"filename": "contract_en.txt", "content": "Project Budget: $40,000 USD fixed price."},
            {"filename": "summary_zh.txt", "content": "项目预算：总费用折合人民币 ¥288,000。"},
        ]
        hints = build_deterministic_conflict_hints(files)
        budget_hints = [h for h in hints if h["category"] == "budget"]
        assert budget_hints == []


class TestTimelineNormalizer:
    def test_multilingual_durations(self):
        assert extract_duration_mentions("en.txt", "Project timeline: 4 months")[0].days == 120
        assert extract_duration_mentions("zh.txt", "预计开发周期为6个月")[0].days == 180
        assert extract_duration_mentions("ru.txt", "Срок реализации: 6 месяцев")[0].days == 180
        assert extract_duration_mentions("kz.txt", "Жобаны іске асыру мерзімі — 6 ай")[0].days == 180

    def test_multilingual_dates_and_mismatch_hint(self):
        files = [
            {"filename": "contract_en.txt", "content": "Project duration: 4 months. Final deadline: 2026-08-31."},
            {"filename": "proposal_zh.txt", "content": "预计开发周期为6个月，计划于2026年10月31日正式交付上线。"},
        ]
        dates_en = extract_date_mentions("contract_en.txt", files[0]["content"])
        dates_zh = extract_date_mentions("proposal_zh.txt", files[1]["content"])
        assert dates_en[0].iso_key == "2026-08-31"
        assert dates_zh[0].iso_key == "2026-10-31"

        hints = build_deterministic_conflict_hints(files)
        tl_hints = [h for h in hints if h["category"] == "timeline"]
        assert len(tl_hints) >= 1

    def test_aligned_bundle_fixture_produces_zero_hints(self):
        bdir = os.path.join("tests", "fixtures", "crosscheck_bundles", "03_aligned_control_bundle")
        files = []
        for fn in sorted(os.listdir(bdir)):
            if fn == "manifest.json":
                continue
            with open(os.path.join(bdir, fn), encoding="utf-8") as f:
                files.append({"filename": fn, "content": f.read()})
        hints = build_deterministic_conflict_hints(files)
        assert hints == []


class TestVerbatimQuoteGrounding:
    def test_chinese_verbatim_quote_verified(self):
        src = "二、项目预算与报价\n项目总预算为50万元人民币（含税）。"
        assert verify_quote_in_source("项目总预算为50万元人民币（含税）", src) is True
        # Full-width vs ASCII punctuation tolerance
        assert verify_quote_in_source("项目总预算为50万元人民币(含税)", src) is True

    def test_kazakh_and_russian_verbatim_quotes_verified(self):
        src = "Жобаның жалпы бюджеті 30 000 000 теңге көлемінде жоспарланған.\nОсновная база данных: PostgreSQL 16."
        assert verify_quote_in_source("30 000 000 теңге көлемінде жоспарланған", src) is True
        assert verify_quote_in_source("Основная база данных: PostgreSQL 16", src) is True

    def test_hallucinated_quote_rejected(self):
        src = "Total contract value: $55,000 USD fixed price. Warranty: 90 days."
        assert verify_quote_in_source("Total contract value: $999,000 EUR with 5-year SLA", src) is False
        assert verify_quote_in_source("项目总预算为800万元人民币", src) is False
