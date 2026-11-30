"""
Deterministic multilingual normalizer and verbatim quote grounding verifier.

Pure Python — zero LLM calls, 100% reproducible:
  1. Cross-currency budget extraction & normalization (CNY/万元/RMB/¥, USD/$,
     EUR/€, KZT/тенге/теңге/₸, RUB/руб/₽).
  2. Multilingual duration & target-date extraction (EN, ZH, RU, KZ).
  3. Cross-file deterministic conflict hint generation for Agent 2.
  4. Unicode-aware verbatim quote grounding (`verify_quote_in_source`) for Agent 4.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from difflib import SequenceMatcher
from typing import Any


# Indicative reference FX rates to USD for cross-currency mismatch alerting.
# Cross-currency discrepancies are only flagged above a generous 12% spread
# so normal market FX fluctuations do not trigger false alarms.
INDICATIVE_USD_RATES: dict[str, float] = {
    "USD": 1.0,
    "EUR": 1.08,       # 1 EUR ≈ $1.08
    "CNY": 1 / 7.20,   # 1 CNY ≈ $0.1389
    "KZT": 1 / 490.0,  # 1 KZT ≈ $0.00204
    "RUB": 1 / 92.0,   # 1 RUB ≈ $0.01087
}

SAME_CURRENCY_DIFF_THRESHOLD = 0.05   # >5% diff in same currency -> mismatch
CROSS_CURRENCY_DIFF_THRESHOLD = 0.12  # >12% diff across currencies -> mismatch


@dataclass
class MoneyMention:
    file: str
    raw_text: str
    amount: float
    currency: str
    usd_equiv: float
    line: str = ""

    def formatted(self) -> str:
        if self.currency == "USD":
            return f"${self.amount:,.0f} USD"
        return f"{self.amount:,.0f} {self.currency} (~${self.usd_equiv:,.0f} USD)"


@dataclass
class DurationMention:
    file: str
    raw_text: str
    days: int
    line: str = ""

    def formatted(self) -> str:
        if self.days % 30 == 0 and self.days >= 30:
            return f"{self.days // 30} months ({self.days}d)"
        if self.days % 7 == 0 and self.days < 60:
            return f"{self.days // 7} weeks ({self.days}d)"
        return f"{self.days} days"


@dataclass
class DateMention:
    file: str
    raw_text: str
    iso_key: str  # YYYY-MM-DD or YYYY-MM
    line: str = ""


def _parse_number(num_str: str) -> float | None:
    """Parse localized numeric strings like '50', '1,200,000', '30 000 000', '12.5'."""
    cleaned = re.sub(r"[\s\u00a0]", "", num_str.strip())
    if not cleaned:
        return None
    # Distinguish decimal comma (e.g. '12,5') vs thousands commas ('1,200,000')
    if "," in cleaned and "." not in cleaned:
        parts = cleaned.split(",")
        if len(parts) == 2 and len(parts[1]) in (1, 2):
            cleaned = f"{parts[0]}.{parts[1]}"
        else:
            cleaned = cleaned.replace(",", "")
    else:
        cleaned = cleaned.replace(",", "")
    try:
        return float(cleaned)
    except ValueError:
        return None


# (compiled_regex, currency_code, scale_multiplier)
_MONEY_PATTERNS: list[tuple[re.Pattern, str, float]] = [
    # Chinese wan-yuan: "50万元", "50万人民币", "12.5万 RMB", "50 万 元"
    (re.compile(r"(\d+(?:[.,]\d+)?)\s*万\s*(?:元|人民币|rmb|cny)?", re.IGNORECASE), "CNY", 10_000.0),
    # Chinese yuan / RMB / ¥: "¥450,000", "RMB 450,000", "450,000元", "450000 CNY"
    (re.compile(r"(?:¥|￥|rmb|cny)\s*(\d[\d,\s.]*\d|\d)", re.IGNORECASE), "CNY", 1.0),
    (re.compile(r"(\d[\d,\s]{2,}(?:\.\d+)?)\s*(?:元|人民币|rmb|cny)\b", re.IGNORECASE), "CNY", 1.0),
    # USD: "$55,000", "$1.2M", "$50K", "55,000 USD"
    (re.compile(r"\$\s*(\d+(?:[.,]\d+)?)\s*[mM]\b"), "USD", 1_000_000.0),
    (re.compile(r"\$\s*(\d+(?:[.,]\d+)?)\s*[kK]\b"), "USD", 1_000.0),
    (re.compile(r"\$\s*(\d[\d,\s]*(?:\.\d+)?)"), "USD", 1.0),
    (re.compile(r"(\d+(?:[.,]\d+)?)\s*(?:m|million|млн\.?)\s*(?:usd|dollars?|долл\w*)", re.IGNORECASE), "USD", 1_000_000.0),
    (re.compile(r"(\d[\d,\s]{2,}(?:\.\d+)?)\s*(?:usd|us\s*dollars?)\b", re.IGNORECASE), "USD", 1.0),
    # EUR: "€40,000", "40,000 EUR"
    (re.compile(r"€\s*(\d[\d,\s]*(?:\.\d+)?)"), "EUR", 1.0),
    (re.compile(r"(\d[\d,\s]{2,}(?:\.\d+)?)\s*(?:eur|euros?)\b", re.IGNORECASE), "EUR", 1.0),
    # KZT (Kazakh Tenge): "30 млн тенге", "30 000 000 тенге/теңге/тнг/₸/KZT"
    (re.compile(r"(\d+(?:[.,]\d+)?)\s*(?:млн\.?|mln|million|m)\s*(?:тенге|теңге|тнг|kzt|₸)", re.IGNORECASE), "KZT", 1_000_000.0),
    (re.compile(r"(\d[\d,\s]{3,}(?:\.\d+)?)\s*(?:тенге|теңге|тнг|kzt|₸)", re.IGNORECASE), "KZT", 1.0),
    # RUB (Russian Ruble): "2.5 млн руб.", "2 500 000 руб./₽/RUB"
    (re.compile(r"(\d+(?:[.,]\d+)?)\s*(?:млн\.?|mln|m)\s*(?:руб\.?|rub|₽)", re.IGNORECASE), "RUB", 1_000_000.0),
    (re.compile(r"(\d[\d,\s]{3,}(?:\.\d+)?)\s*(?:руб\.?|rub|₽)", re.IGNORECASE), "RUB", 1.0),
]


def extract_money_mentions(filename: str, text: str) -> list[MoneyMention]:
    """Extract normalized monetary amounts from a single document with line citations."""
    mentions: list[MoneyMention] = []
    seen_spans: set[tuple[int, int]] = set()
    lines = (text or "").splitlines()

    for idx, line in enumerate(lines, 1):
        line_spans: list[tuple[int, int]] = []
        for pat, currency, scale in _MONEY_PATTERNS:
            for m in pat.finditer(line):
                span = (m.start(), m.end())
                if any(not (span[1] <= s[0] or span[0] >= s[1]) for s in line_spans):
                    continue
                val = _parse_number(m.group(1))
                if val is None or val <= 0:
                    continue
                amount = val * scale
                usd_equiv = amount * INDICATIVE_USD_RATES[currency]
                # Filter out tiny noise numbers like "$1" or "2元"
                if usd_equiv < 50:
                    continue
                key = (idx, int(amount))
                if key in seen_spans:
                    continue
                seen_spans.add(key)
                line_spans.append(span)
                mentions.append(
                    MoneyMention(
                        file=filename,
                        raw_text=m.group(0).strip(),
                        amount=amount,
                        currency=currency,
                        usd_equiv=usd_equiv,
                        line=str(idx),
                    )
                )
    return mentions


_DURATION_PATTERNS: list[tuple[re.Pattern, int]] = [
    # English
    (re.compile(r"\b(\d+(?:\.\d+)?)\s*(?:months?|mos?\.?)\b", re.IGNORECASE), 30),
    (re.compile(r"\b(\d+(?:\.\d+)?)\s*(?:weeks?|wks?\.?)\b", re.IGNORECASE), 7),
    (re.compile(r"\b(\d+(?:\.\d+)?)\s*(?:years?|yrs?\.?)\b", re.IGNORECASE), 365),
    (re.compile(r"\b(\d+)\s*(?:calendar\s+|business\s+|working\s+)?days?\b", re.IGNORECASE), 1),
    # Chinese (require 个月 for duration so calendar months like "9月" in "2026年9月30日" never misfire)
    (re.compile(r"(\d+(?:\.\d+)?)\s*个月"), 30),
    (re.compile(r"(\d+(?:\.\d+)?)\s*(?:周|星期)"), 7),
    (re.compile(r"(?<!\d)(\d{1,2}(?:\.\d+)?)\s*年(?!\d)"), 365),
    (re.compile(r"(\d+)\s*(?:个工作日|天)"), 1),
    # Russian
    (re.compile(r"\b(\d+(?:\.\d+)?)\s*(?:месяц(?:ев|а)?|мес\.?)\b", re.IGNORECASE), 30),
    (re.compile(r"\b(\d+(?:\.\d+)?)\s*(?:недел(?:ь|и|я|ю)?|нед\.?)\b", re.IGNORECASE), 7),
    (re.compile(r"\b(\d+(?:\.\d+)?)\s*(?:год(?:а|ов)?|лет)\b", re.IGNORECASE), 365),
    (re.compile(r"\b(\d+)\s*(?:рабочих\s+|календарных\s+)?(?:дней|дня|день)\b", re.IGNORECASE), 1),
    # Kazakh
    (re.compile(r"\b(\d+(?:\.\d+)?)\s*ай(?:ға|да|дың)?\b", re.IGNORECASE), 30),
    (re.compile(r"\b(\d+(?:\.\d+)?)\s*апта(?:ға|да)?\b", re.IGNORECASE), 7),
    (re.compile(r"\b(\d+(?:\.\d+)?)\s*жыл(?:ға|да)?\b", re.IGNORECASE), 365),
    (re.compile(r"\b(\d+)\s*күн(?:ге|де)?\b", re.IGNORECASE), 1),
]

_TIMELINE_CONTEXT_RE = re.compile(
    r"(?:timeline|duration|deadline|deliver|launch|schedule|milestone|phase|project|"
    r"工期|周期|交付|上线|期限|阶段|时间|预计|"
    r"срок|длительность|релиз|запуск|этап|график|"
    r"мерзім|ұзақтығ|аяқтау|іске қосу)",
    re.IGNORECASE,
)


def extract_duration_mentions(filename: str, text: str) -> list[DurationMention]:
    """Extract normalized project durations (in days) from lines with timeline context."""
    mentions: list[DurationMention] = []
    lines = (text or "").splitlines()
    for idx, line in enumerate(lines, 1):
        # Skip pure warranty/retention/payment-net lines unless timeline context appears
        if not _TIMELINE_CONTEXT_RE.search(line) and re.search(
            r"(?:warranty|guarantee|net\s+\d+|保修|质保|гаранти|кепілдік)", line, re.IGNORECASE
        ):
            continue
        # Strip calendar dates before duration scanning so "2026年9月30日" never triggers duration matches
        scan_line = re.sub(r"20\d{2}年\d{1,2}月(?:\d{1,2}日)?", " ", line)
        for pat, mult in _DURATION_PATTERNS:
            for m in pat.finditer(scan_line):
                val = _parse_number(m.group(1))
                if val is None or val <= 0:
                    continue
                days = int(round(val * mult))
                # Ignore implausible durations (< 7 days or > 10 years) for project timeline hints
                if days < 7 or days > 3650:
                    continue
                # Require timeline context for short day counts so "Net 30 days" payment terms don't pollute
                if mult == 1 and not _TIMELINE_CONTEXT_RE.search(line):
                    continue
                mentions.append(
                    DurationMention(
                        file=filename,
                        raw_text=m.group(0).strip(),
                        days=days,
                        line=str(idx),
                    )
                )
    return mentions


_DATE_PATTERNS = [
    re.compile(r"\b(20\d{2})-(\d{2})-(\d{2})\b"),
    re.compile(r"\b(\d{2})\.(\d{2})\.(20\d{2})\b"),
    re.compile(r"(20\d{2})年(\d{1,2})月(?:(\d{1,2})日)?"),
]


def extract_date_mentions(filename: str, text: str) -> list[DateMention]:
    """Extract explicit calendar dates (ISO, DD.MM.YYYY, YYYY年M月D日)."""
    mentions: list[DateMention] = []
    lines = (text or "").splitlines()
    for idx, line in enumerate(lines, 1):
        if not _TIMELINE_CONTEXT_RE.search(line):
            continue
        for pat in _DATE_PATTERNS:
            for m in pat.finditer(line):
                g = m.groups()
                if pat is _DATE_PATTERNS[0]:
                    iso = f"{g[0]}-{g[1]}-{g[2]}"
                elif pat is _DATE_PATTERNS[1]:
                    iso = f"{g[2]}-{g[1]}-{g[0]}"
                else:
                    mon = f"{int(g[1]):02d}"
                    iso = f"{g[0]}-{mon}-{int(g[2]):02d}" if g[2] else f"{g[0]}-{mon}"
                mentions.append(DateMention(file=filename, raw_text=m.group(0), iso_key=iso, line=str(idx)))
    return mentions


def build_deterministic_conflict_hints(files_data: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """
    Compare normalized budgets and timelines across different files to produce
    100% deterministic conflict hints passed into Agent 2.
    """
    hints: list[dict[str, Any]] = []

    # 1. Primary (largest) monetary amount per file
    per_file_money: dict[str, MoneyMention] = {}
    for f in files_data:
        ms = extract_money_mentions(f["filename"], f["content"])
        if ms:
            per_file_money[f["filename"]] = max(ms, key=lambda x: x.usd_equiv)

    if len(per_file_money) >= 2:
        items = list(per_file_money.values())
        currencies = {m.currency for m in items}
        lo = min(items, key=lambda x: x.usd_equiv)
        hi = max(items, key=lambda x: x.usd_equiv)
        rel_diff = (hi.usd_equiv - lo.usd_equiv) / max(hi.usd_equiv, 1.0)
        threshold = SAME_CURRENCY_DIFF_THRESHOLD if len(currencies) == 1 else CROSS_CURRENCY_DIFF_THRESHOLD
        if rel_diff > threshold:
            conflict_type = "direct_contradiction" if len(currencies) == 1 else "cross_currency_mismatch"
            hints.append(
                {
                    "category": "budget",
                    "conflict_type": conflict_type,
                    "severity": "high",
                    "summary": (
                        f"Budget mismatch ({rel_diff * 100:.0f}% spread): "
                        + " vs. ".join(f"{m.file} [line {m.line}]: '{m.raw_text}' ({m.formatted()})" for m in items)
                    ),
                    "evidence": [
                        {
                            "file": m.file,
                            "location": f"line {m.line}",
                            "original_quote": m.raw_text,
                            "normalized_value": m.formatted(),
                        }
                        for m in items
                    ],
                }
            )

    # 2. Primary (longest) project duration per file
    per_file_dur: dict[str, DurationMention] = {}
    for f in files_data:
        ds = extract_duration_mentions(f["filename"], f["content"])
        if ds:
            per_file_dur[f["filename"]] = max(ds, key=lambda x: x.days)

    if len(per_file_dur) >= 2:
        items = list(per_file_dur.values())
        lo_d = min(items, key=lambda x: x.days)
        hi_d = max(items, key=lambda x: x.days)
        rel_diff = (hi_d.days - lo_d.days) / max(hi_d.days, 1)
        if rel_diff >= 0.20 and (hi_d.days - lo_d.days) >= 14:
            hints.append(
                {
                    "category": "timeline",
                    "conflict_type": "timeline_mismatch",
                    "severity": "high",
                    "summary": (
                        f"Project duration mismatch: "
                        + " vs. ".join(f"{d.file} [line {d.line}]: '{d.raw_text}' ({d.formatted()})" for d in items)
                    ),
                    "evidence": [
                        {
                            "file": d.file,
                            "location": f"line {d.line}",
                            "original_quote": d.raw_text,
                            "normalized_value": d.formatted(),
                        }
                        for d in items
                    ],
                }
            )

    # 3. Target delivery dates across files
    per_file_dates: dict[str, DateMention] = {}
    for f in files_data:
        dts = extract_date_mentions(f["filename"], f["content"])
        if dts:
            per_file_dates[f["filename"]] = dts[-1]  # final target date in doc

    if len(per_file_dates) >= 2:
        iso_vals = {d.iso_key[:7] for d in per_file_dates.values()}  # compare YYYY-MM
        if len(iso_vals) >= 2:
            items = list(per_file_dates.values())
            hints.append(
                {
                    "category": "timeline",
                    "conflict_type": "timeline_mismatch",
                    "severity": "high",
                    "summary": (
                        "Target delivery date mismatch: "
                        + " vs. ".join(f"{d.file} [line {d.line}]: '{d.raw_text}' ({d.iso_key})" for d in items)
                    ),
                    "evidence": [
                        {
                            "file": d.file,
                            "location": f"line {d.line}",
                            "original_quote": d.raw_text,
                            "normalized_value": d.iso_key,
                        }
                        for d in items
                    ],
                }
            )

    return hints


# ── Verbatim Quote Grounding Gate (Unicode: EN / ZH / RU / KZ) ───────────────

_PUNCT_TRANSLATE = str.maketrans(
    {
        "，": ",",
        "。": ".",
        "：": ":",
        "；": ";",
        "（": "(",
        "）": ")",
        "“": '"',
        "”": '"',
        "‘": "'",
        "’": "'",
        "«": '"',
        "»": '"',
        "—": "-",
        "–": "-",
        "－": "-",
        "￥": "¥",
    }
)


def _normalize_for_match(text: str) -> str:
    s = (text or "").translate(_PUNCT_TRANSLATE).lower()
    s = re.sub(r"\s+", " ", s).strip()
    return s


def _strip_alnum_only(text: str) -> str:
    """Keep Unicode letters (Latin, Cyrillic, Kazakh, CJK) and digits only."""
    return "".join(ch for ch in _normalize_for_match(text) if ch.isalnum())


def verify_quote_in_source(quote: str, source_text: str) -> bool:
    """
    Deterministically verify that `quote` is grounded in `source_text`.
    Works across English, Chinese (CJK), Russian, and Kazakh Unicode scripts.
    """
    q_norm = _normalize_for_match(quote)
    s_norm = _normalize_for_match(source_text)
    if not q_norm or not s_norm or len(q_norm) < 2:
        return False

    # Stage 1: Exact whitespace/punctuation-normalized substring match
    if q_norm in s_norm:
        return True

    # Stage 2: Alphanumeric-only substring match (handles PDF line-break/table pipes)
    q_alnum = _strip_alnum_only(q_norm)
    s_alnum = _strip_alnum_only(s_norm)
    if len(q_alnum) >= 4 and q_alnum in s_alnum:
        return True

    # Stage 3: High-similarity sliding window for long multi-clause quotes
    if len(q_alnum) >= 12 and len(s_alnum) >= len(q_alnum):
        matcher = SequenceMatcher(None, q_alnum, s_alnum, autojunk=False)
        match = matcher.find_longest_match(0, len(q_alnum), 0, len(s_alnum))
        if match.size / len(q_alnum) >= 0.72:
            return True

    return False
