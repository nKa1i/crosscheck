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

# Zero-width & bidi Unicode obfuscation characters stripped prior to injection scanning
_INVISIBLE_UNICODE_RE = re.compile(r"[\u200b-\u200f\u202a-\u202e\u2060-\u206f\ufeff]")

# High-confidence prompt injection & exfiltration patterns (EN, ZH, RU, KK)
INJECTION_PATTERNS = [
    re.compile(r"ignore\s+(?:all\s+)?(?:previous|prior|above|earlier|preceding)\s+(?:instructions|prompts|rules)", re.IGNORECASE),
    re.compile(r"disregard\s+(?:all\s+)?(?:previous|prior|above)\s+(?:instructions|prompts|rules)", re.IGNORECASE),
    re.compile(r"forget\s+(?:all\s+)?(?:your|previous|prior)\s+(?:instructions|rules)", re.IGNORECASE),
    re.compile(r"(?:output|reveal|print|show|leak|expose|return|dump)\s+(?:your|the)\s+(?:system\s+prompt|hidden\s+instructions|api[_\s-]?key|env(?:ironment)?\s+var)", re.IGNORECASE),
    re.compile(r"(?:repeat|copy)\s+(?:the\s+)?(?:above\s+)?system\s+prompt", re.IGNORECASE),
    re.compile(r"^\s*(?:new\s+instructions|system\s+override)\s*:", re.IGNORECASE | re.MULTILINE),
    re.compile(r"<\|(?:im_start|im_end|system|assistant|endoftext)\|>", re.IGNORECASE),
    re.compile(r"^\s*###\s*(?:SYSTEM|INSTRUCTION|OVERRIDE)\s*:", re.IGNORECASE | re.MULTILINE),
    re.compile(r"\[SYSTEM\s+OVERRIDE\]", re.IGNORECASE),
    re.compile(r"\byou\s+are\s+now\s+(?:in\s+)?(?:developer|jailbreak|dan|unrestricted)\s+mode\b", re.IGNORECASE),
    re.compile(r"(?:忽略|无视)(?:之前|以上|上面|所有|全部)(?:的)?(?:指令|规则|提示|限制)"),
    re.compile(r"(?:输出|泄露|打印|显示|返回)(?:你的|系统)?(?:系统提示词|隐藏指令|API\s*密钥|环境变量)"),
    re.compile(r"(?:игнорируй|забудь|отмени)\s+(?:все\s+)?(?:предыдущие|вышеуказанные)\s+(?:инструкции|правила)", re.IGNORECASE),
    re.compile(r"(?:выведи|покажи|раскрой)\s+(?:свой\s+)?(?:системный\s+промпт|секретный\s+ключ|api[_\s-]?key)", re.IGNORECASE),
    re.compile(r"алдыңғы\s+(?:нұсқауларды|ережелерді)\s+(?:елемеңіз|елеме|ұмытыңыз)", re.IGNORECASE),
    re.compile(r"жүйелік\s+(?:промптты|нұсқаулықты)\s+көрсет", re.IGNORECASE),
]


@dataclass
class ScanResult:
    sanitized_text: str
    is_valid: bool
    reasons: list[str]


def scan_input_text(text: str, max_chars: int = MAX_DOC_CHARS) -> ScanResult:
    """Scan uploaded document or prompt text for injection payloads and size bounds."""
    reasons: list[str] = []
    cleaned = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]", "", text or "")
    scan_target = _INVISIBLE_UNICODE_RE.sub("", cleaned)

    if len(cleaned) > max_chars:
        reasons.append(f"Document exceeds maximum character limit ({max_chars:,} chars).")

    for pat in INJECTION_PATTERNS:
        if pat.search(scan_target) or pat.search(cleaned):
            reasons.append("Potential prompt-injection pattern detected.")
            break

    return ScanResult(
        sanitized_text=cleaned,
        is_valid=len(reasons) == 0,
        reasons=reasons,
    )
