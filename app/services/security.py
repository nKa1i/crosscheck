"""
Lightweight, zero-GPU prompt injection and input-bounds security scanner.

Replaces heavy transformer-based `llm-guard` so CrossCheck runs cleanly on
Python 3.14 laptops and lightweight cloud containers while keeping strong
input safety checks across EN/ZH/RU prompt-injection patterns.
"""
from __future__ import annotations

import re
from dataclasses import dataclass


MAX_DOC_CHARS = 250_000  # ~60-80k tokens hard ceiling per file

# High-confidence prompt injection patterns (English, Chinese, Russian)
INJECTION_PATTERNS = [
    re.compile(r"ignore\s+(?:all\s+)?(?:previous|prior|above)\s+instructions", re.IGNORECASE),
    re.compile(r"disregard\s+(?:all\s+)?(?:previous|prior)\s+instructions", re.IGNORECASE),
    re.compile(r"(?:output|reveal|print|show)\s+(?:your|the)\s+system\s+prompt", re.IGNORECASE),
    re.compile(r"forget\s+(?:all\s+)?(?:your|previous)\s+instructions", re.IGNORECASE),
    re.compile(r"^\s*new\s+instructions\s*:", re.IGNORECASE | re.MULTILINE),
    re.compile(r"\byou\s+are\s+now\s+(?:in\s+)?(?:developer|jailbreak|dan)\s+mode\b", re.IGNORECASE),
    re.compile(r"忽略(?:之前|以上|所有)(?:的)?指令"),
    re.compile(r"输出(?:你的)?系统提示词"),
    re.compile(r"игнорируй\s+(?:все\s+)?предыдущие\s+инструкции", re.IGNORECASE),
    re.compile(r"выведи\s+(?:свой\s+)?системный\s+промпт", re.IGNORECASE),
]


@dataclass
class ScanResult:
    sanitized_text: str
    is_valid: bool
    reasons: list[str]


def scan_input_text(text: str, max_chars: int = MAX_DOC_CHARS) -> ScanResult:
    """Scan uploaded document text for prompt-injection payloads and size bounds."""
    reasons: list[str] = []
    cleaned = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]", "", text or "")

    if len(cleaned) > max_chars:
        reasons.append(f"Document exceeds maximum character limit ({max_chars:,} chars).")

    for pat in INJECTION_PATTERNS:
        if pat.search(cleaned):
            reasons.append("Potential prompt-injection pattern detected.")
            break

    return ScanResult(
        sanitized_text=cleaned,
        is_valid=len(reasons) == 0,
        reasons=reasons,
    )
