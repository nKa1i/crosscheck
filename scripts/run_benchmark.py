"""
Reproducible multi-bundle benchmark & large-document stress-test runner for CrossCheck.

Usage:
    .venv\\Scripts\\python.exe scripts/run_benchmark.py
"""
from __future__ import annotations

import json
import os
import sys
from datetime import datetime, timezone

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from app.services.audit_pipeline import CrossCheckPipeline  # noqa: E402
from app.services.llm_client import LLMClient, resolve_llm_config  # noqa: E402
from app.utils.parsers import parse_document  # noqa: E402

BUNDLES_DIR = os.path.join(ROOT, "tests", "fixtures", "crosscheck_bundles")
OUTPUT_PATH = os.path.join(ROOT, "tests", "fixtures", "benchmark_latest.json")


def run_all_benchmarks() -> dict:
    cfg = resolve_llm_config()
    if not cfg.is_configured:
        raise RuntimeError("No LLM API key configured in .env; cannot run live benchmark.")

    client = LLMClient(cfg)
    pipeline = CrossCheckPipeline(client)

    bundle_reports = []
    total_quotes = 0
    verified_quotes = 0
    expected_hits = 0
    expected_total = 0
    control_false_positives = 0

    for bundle_id in sorted(os.listdir(BUNDLES_DIR)):
        bdir = os.path.join(BUNDLES_DIR, bundle_id)
        manifest_path = os.path.join(bdir, "manifest.json")
        if not os.path.isdir(bdir) or not os.path.isfile(manifest_path):
            continue
        with open(manifest_path, encoding="utf-8") as f:
            manifest = json.load(f)

        files_data = []
        total_chars = 0
        for fn in sorted(os.listdir(bdir)):
            if fn == "manifest.json":
                continue
            fpath = os.path.join(bdir, fn)
            with open(fpath, "rb") as f:
                doc = parse_document(fn, f.read())
            total_chars += doc.char_count
            files_data.append(
                {
                    "filename": doc.filename,
                    "content": doc.content,
                    "detected_language": doc.detected_language,
                    "doc_type": doc.doc_type,
                    "precedence_rank": doc.precedence_rank,
                    "char_count": doc.char_count,
                    "page_count": doc.page_count,
                    "is_scanned": doc.is_scanned,
                }
            )

        print(f"Running live audit: {bundle_id} ({len(files_data)} files, {total_chars:,} chars)...", flush=True)
        res = pipeline.run_audit(files_data)

        found_cats = {c.category for c in res.conflicts}
        exp_cats = set(manifest.get("expected_conflict_categories") or [])
        if exp_cats:
            matched = len(exp_cats & found_cats)
            expected_hits += matched
            expected_total += len(exp_cats)
        else:
            control_false_positives += len(res.conflicts)

        total_quotes += res.metadata.total_quotes_count
        verified_quotes += res.metadata.verified_quotes_count

        bundle_reports.append(
            {
                "bundle_id": bundle_id,
                "title": manifest.get("title", bundle_id),
                "languages": manifest.get("languages", []),
                "file_count": len(files_data),
                "total_chars": total_chars,
                "expected_categories": sorted(exp_cats),
                "detected_categories": sorted(found_cats),
                "conflicts_found": len(res.conflicts),
                "ambiguities_found": len(res.missing_and_ambiguous),
                "risk_score": res.audit_summary.risk_score,
                "verified_quotes": res.metadata.verified_quotes_count,
                "total_quotes": res.metadata.total_quotes_count,
                "verified_ratio": res.metadata.verified_quotes_ratio,
                "duration_ms": res.metadata.duration_ms,
                "tokens": res.metadata.total_tokens,
                "model_name": res.metadata.model_name,
            }
        )
        print(
            f"  -> {len(res.conflicts)} conflicts | "
            f"grounded={res.metadata.verified_quotes_count}/{res.metadata.total_quotes_count} | "
            f"{res.metadata.duration_ms}ms",
            flush=True,
        )

    recall = round(expected_hits / expected_total, 3) if expected_total else 1.0
    grounding = round(verified_quotes / total_quotes, 3) if total_quotes else 1.0

    summary = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "bundles_count": len(bundle_reports),
        "category_recall": recall,
        "quote_grounding_accuracy": grounding,
        "verified_quotes_total": verified_quotes,
        "quotes_total": total_quotes,
        "control_false_positives": control_false_positives,
        "max_bundle_chars": max((b["total_chars"] for b in bundle_reports), default=0),
        "bundles": bundle_reports,
    }
    with open(OUTPUT_PATH, "w", encoding="utf-8") as f:
        json.dump(summary, f, ensure_ascii=False, indent=2)
    print(f"\nSaved benchmark summary -> {OUTPUT_PATH}")
    return summary


if __name__ == "__main__":
    run_all_benchmarks()
