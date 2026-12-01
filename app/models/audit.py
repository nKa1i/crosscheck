"""
CrossCheck v2 Conflict-First Audit Schema (Pydantic v2).

Every extracted claim and conflict carries a verbatim `original_quote` in the
source document's native language (EN/ZH/RU/KZ) alongside an English summary so
the deterministic Grounding Gate can verify every finding directly against the
uploaded raw files.
"""
from __future__ import annotations

from typing import Literal
from pydantic import BaseModel, Field


DocType = Literal[
    "contract",
    "sow",
    "proposal",
    "tech_spec",
    "chat_notes",
    "source_code",
    "other",
]

ConflictCategory = Literal[
    "budget",
    "timeline",
    "scope",
    "technical",
    "legal_sla",
    "deliverable",
    "team",
]

SeverityLevel = Literal["high", "medium", "low"]

ConflictType = Literal[
    "direct_contradiction",
    "cross_currency_mismatch",
    "precedence_override",
    "spec_vs_code",
    "timeline_mismatch",
    "policy_violation",
]


class DocumentInfo(BaseModel):
    filename: str
    detected_language: str = Field(default="en", description="zh | ru | kk | en | mixed")
    doc_type: DocType = "other"
    precedence_rank: int = Field(
        default=3,
        ge=1,
        le=10,
        description="Authority rank: 1 = highest (Contract), 5 = lowest (Chat/Notes)",
    )
    char_count: int = 0
    page_count: int = 1
    is_scanned: bool = False


class EvidenceItem(BaseModel):
    file: str = Field(description="Exact uploaded filename.")
    location: str = Field(default="", description="Line number or page marker, e.g. 'page 2' or 'line 14'.")
    original_quote: str = Field(
        default="",
        description="Verbatim quote copied directly from the source file in its original language.",
    )
    english_summary: str = Field(default="", description="Concise English summary of what this quote states.")
    normalized_value: str = Field(
        default="",
        description="Optional normalized comparable value, e.g. '500,000 CNY (~$69,400)' or '180 days'.",
    )
    verified_in_source: bool = Field(
        default=False,
        description="Set deterministically by Agent 4 after checking original_quote against the raw file.",
    )


class ConflictItem(BaseModel):
    id: str = Field(description="Stable conflict ID such as C-01.")
    category: ConflictCategory = "scope"
    severity: SeverityLevel = "medium"
    conflict_type: ConflictType = "direct_contradiction"
    title: str = Field(description="Short clear title of the discrepancy.")
    explanation: str = Field(description="Why these two or more sources cannot coexist as written.")
    evidence: list[EvidenceItem] = Field(default_factory=list)
    impact: str = Field(default="", description="Business, financial, legal, or delivery risk if unresolved.")
    recommended_resolution: str = Field(
        default="",
        description="Actionable suggestion (respecting document precedence where relevant).",
    )
    resolved: bool = False
    chosen_resolution: str = ""


class AmbiguityItem(BaseModel):
    id: str = Field(description="Stable ambiguity/gap ID such as A-01.")
    category: ConflictCategory = "scope"
    severity: SeverityLevel = "medium"
    title: str
    description: str
    source_file: str = ""
    location: str = ""
    original_quote: str = ""
    suggested_clause: str = ""
    verified_in_source: bool = False


class SpecFact(BaseModel):
    text: str = "No data"
    source: str = ""
    source_line: str = ""
    original_quote: str = ""
    has_conflict: bool = False
    conflict_details: str = ""
    verified_in_source: bool = False


class UnifiedSpec(BaseModel):
    project_name: str = ""
    project_overview: str = ""
    goals: list[SpecFact] = Field(default_factory=list)
    requirements: list[SpecFact] = Field(default_factory=list)
    technical_solution: SpecFact = Field(default_factory=SpecFact)
    architecture: SpecFact = Field(default_factory=SpecFact)
    team: list[SpecFact] = Field(default_factory=list)
    timeline: SpecFact = Field(default_factory=SpecFact)
    budget: SpecFact = Field(default_factory=SpecFact)
    risks: list[SpecFact] = Field(default_factory=list)


class ClarificationDraft(BaseModel):
    subject: str = ""
    english_body: str = ""
    chinese_body: str = ""
    questions_checklist: list[str] = Field(default_factory=list)


class ConflictCounts(BaseModel):
    high: int = 0
    medium: int = 0
    low: int = 0
    total: int = 0
    ambiguities: int = 0


class AuditSummary(BaseModel):
    project_name: str = ""
    risk_score: int = Field(default=0, ge=0, le=100)
    risk_level: Literal["low", "medium", "high", "critical"] = "low"
    executive_verdict: str = ""
    conflict_counts: ConflictCounts = Field(default_factory=ConflictCounts)
    documents_analyzed: list[DocumentInfo] = Field(default_factory=list)


class AgentTraceStep(BaseModel):
    agent: str
    status: Literal["completed", "fallback", "skipped"] = "completed"
    duration_ms: int = 0
    tokens: int = 0
    summary: str = ""


class AuditMetadata(BaseModel):
    provider: str = ""
    model_name: str = ""
    total_tokens: int = 0
    duration_ms: int = 0
    llm_calls: int = 0
    verified_quotes_ratio: float = 0.0
    verified_quotes_count: int = 0
    total_quotes_count: int = 0
    deterministic_hints_count: int = 0
    project_name: str = ""
    playbook: str = "general"
    custom_rules_count: int = 0
    agent_trace: list[AgentTraceStep] = Field(default_factory=list)


class AuditResult(BaseModel):
    schema_version: str = "2.0"
    audit_summary: AuditSummary = Field(default_factory=AuditSummary)
    conflicts: list[ConflictItem] = Field(default_factory=list)
    missing_and_ambiguous: list[AmbiguityItem] = Field(default_factory=list)
    unified_spec: UnifiedSpec = Field(default_factory=UnifiedSpec)
    clarification_draft: ClarificationDraft = Field(default_factory=ClarificationDraft)
    metadata: AuditMetadata = Field(default_factory=AuditMetadata)
