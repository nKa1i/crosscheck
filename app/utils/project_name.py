from datetime import datetime, timezone


def extract_project_name(result: dict) -> str:
    """
    Derive a human-readable project name from a CrossCheck v2 or legacy v1 result dict.

    Fallback chain:
      1. result["audit_summary"]["project_name"]       (CrossCheck v2)
      2. result["unified_spec"]["project_name"]        (CrossCheck v2)
      3. result["document_extended"]["project_name"]   (Legacy v1)
      4. First sentence of project_overview            (Legacy v1)
      5. "Audit DD Mon YYYY"                           (Date fallback)
    """
    if not isinstance(result, dict):
        return f"Audit {datetime.now(timezone.utc).strftime('%d %b %Y')}"

    # CrossCheck v2
    summary = result.get("audit_summary") or {}
    if isinstance(summary, dict):
        name = (summary.get("project_name") or "").strip()[:60]
        if name and name.lower() != "untitled audit":
            return name

    uspec = result.get("unified_spec") or {}
    if isinstance(uspec, dict):
        name = (uspec.get("project_name") or "").strip()[:60]
        if name and name.lower() != "untitled audit":
            return name

    # Legacy v1 compatibility
    doc_data = result.get("document_extended") or result.get("document") or {}
    llm_name = (doc_data.get("project_name") or "").strip()[:50]
    if not llm_name:
        overview = doc_data.get("project_overview") or ""
        if isinstance(overview, dict):
            overview = overview.get("text") or ""
        llm_name = overview.split(".")[0].strip()[:50] if overview else ""

    return llm_name if llm_name else f"Analysis {datetime.now(timezone.utc).strftime('%d %b %Y')}"
