"""
FastAPI routes for CrossCheck — Multi-Agent Cross-Language Spec & Contract Conflict Auditor.
"""
from __future__ import annotations

import asyncio
import io
import json
import os
import pathlib
import re
import time
import uuid
import zipfile
from collections import defaultdict
from datetime import datetime, timezone
from typing import List, Optional

from fastapi import APIRouter, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import HTMLResponse, JSONResponse, StreamingResponse

from app.services.audit_pipeline import (
    CrossCheckPipeline,
    answer_audit_question,
    generate_amendment_addendum,
)
from app.services.export_service import generate_docx, generate_pdf
from app.services.llm_client import LLMClient, resolve_llm_config
from app.services.sanitizer import sanitize_result
from app.services.security import scan_input_text
from app.utils.parsers import parse_document
from app.utils.project_name import extract_project_name

router = APIRouter()

SAMPLES_DIR = os.path.join(os.getcwd(), "tests", "dummy_data")
SHARED_DIR = os.path.join(SAMPLES_DIR, "_shared")
FEEDBACK_FILE = os.path.join(SAMPLES_DIR, "_pilot_feedback.json")
DEMO_BUNDLES_DIR = os.path.join(os.getcwd(), "tests", "fixtures", "crosscheck_bundles")
BENCHMARK_FILE = os.path.join(os.getcwd(), "tests", "fixtures", "benchmark_latest.json")

# ── File upload limits & whitelist ───────────────────────────────────────────
ALLOWED_EXTENSIONS = {
    ".txt", ".pdf", ".docx",
    ".py", ".js", ".ts", ".jsx", ".tsx",
    ".java", ".go", ".rs", ".cpp", ".c", ".h",
    ".md", ".json", ".yaml", ".yml", ".toml",
    ".csv", ".html", ".css",
}
MAX_FILE_BYTES = 10 * 1024 * 1024   # 10 MB per file
MAX_TOTAL_BYTES = 30 * 1024 * 1024  # 30 MB across all files
MAX_FILES = 10

# ── Per-session rate limiter (in-memory, resets on redeploy) ─────────────────
_rate_limit_store: dict[str, list[float]] = defaultdict(list)
RATE_LIMIT_MAX = 5
RATE_LIMIT_WINDOW = 3600  # seconds


def _check_rate_limit(session_id: str) -> bool:
    """Return True if allowed, False if rate limit exceeded."""
    now = time.time()
    cutoff = now - RATE_LIMIT_WINDOW
    _rate_limit_store[session_id] = [t for t in _rate_limit_store[session_id] if t > cutoff]
    if len(_rate_limit_store[session_id]) >= RATE_LIMIT_MAX:
        return False
    _rate_limit_store[session_id].append(now)
    return True


def get_session_dir(request: Request) -> str:
    """Return a session-scoped archive subdirectory, creating it if needed."""
    session_id = request.headers.get("X-Session-Id", "default")
    if not re.match(r"^[a-f0-9-]{36}$", session_id):
        session_id = "default"
    path = os.path.join(SAMPLES_DIR, session_id)
    os.makedirs(path, exist_ok=True)
    return path


def _sse(event: str, data: str) -> str:
    """Format a Server-Sent Event string."""
    return f"event: {event}\ndata: {data}\n\n"


def _build_client_for_request(request: Request) -> LLMClient:
    """Resolve active LLM config with optional per-request header overrides."""
    cfg = resolve_llm_config(
        provider_override=request.headers.get("X-LLM-Provider"),
        model_override=request.headers.get("X-LLM-Model"),
        api_key_override=request.headers.get("X-LLM-Api-Key"),
        base_url_override=request.headers.get("X-LLM-Base-Url"),
    )
    return LLMClient(cfg)


# ── Configuration & Health Endpoints ─────────────────────────────────────────

@router.get("/api/config")
async def get_config():
    """Return active LLM provider & model configuration (never returns secrets)."""
    cfg = resolve_llm_config()
    return JSONResponse({**cfg.public_dict(), "runtime": "python"})


@router.post("/api/test-connection")
async def test_provider_connection(request: Request):
    """Test configured or per-request BYOK LLM provider credentials with a lightweight ping."""
    llm_client = _build_client_for_request(request)
    if not llm_client.config.is_configured:
        raise HTTPException(
            status_code=400,
            detail=f"API key is missing for provider '{llm_client.config.provider}'. Enter your API key and try again.",
        )
    t0 = time.time()
    try:
        resp = llm_client.complete_json(
            system_prompt='You are a connectivity check. Return JSON {"status": "ok"}.',
            user_prompt="Ping",
            temperature=0.0,
        )
        latency_ms = int((time.time() - t0) * 1000)
        return JSONResponse({
            "ok": True,
            "provider": llm_client.config.provider,
            "model": resp.model or llm_client._resolve_model(),
            "latency_ms": latency_ms,
            "using_byok": bool(request.headers.get("X-LLM-Api-Key")),
        })
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Provider connection test failed: {exc}")


@router.get("/api/demo-bundles")
async def list_demo_bundles():
    """List built-in synthetic multilingual demo bundles for one-click auditing."""
    bundles = []
    if os.path.isdir(DEMO_BUNDLES_DIR):
        for entry in sorted(os.listdir(DEMO_BUNDLES_DIR)):
            bdir = os.path.join(DEMO_BUNDLES_DIR, entry)
            manifest_path = os.path.join(bdir, "manifest.json")
            if os.path.isdir(bdir) and os.path.isfile(manifest_path):
                with open(manifest_path, encoding="utf-8") as f:
                    manifest = json.load(f)
                files = sorted(fn for fn in os.listdir(bdir) if fn != "manifest.json")
                total_chars = sum(
                    os.path.getsize(os.path.join(bdir, fn))
                    for fn in files
                    if os.path.isfile(os.path.join(bdir, fn))
                )
                bundles.append({**manifest, "id": entry, "files": files, "total_bytes": total_chars})
    return JSONResponse({"bundles": bundles})


@router.get("/api/benchmark/summary")
async def get_benchmark_summary():
    """Return latest multi-bundle & large-document stress-test benchmark metrics."""
    if not os.path.isfile(BENCHMARK_FILE):
        return JSONResponse({"available": False, "bundles": []})
    with open(BENCHMARK_FILE, encoding="utf-8") as f:
        data = json.load(f)
    return JSONResponse({"available": True, **data})


# ── Session Archive CRUD ─────────────────────────────────────────────────────

@router.get("/api/samples")
async def list_samples(request: Request):
    """Return sorted list of available archived audit JSONs for this session."""
    session_dir = get_session_dir(request)
    if not os.path.isdir(session_dir):
        return JSONResponse({"files": [], "dir": session_dir})
    files = sorted(f for f in os.listdir(session_dir) if f.endswith(".json"))
    return JSONResponse({"files": files, "count": len(files)})


@router.get("/api/samples/{filename}")
async def get_sample(filename: str, request: Request):
    """Return the content of one archived audit JSON."""
    if "/" in filename or "\\" in filename or ".." in filename:
        raise HTTPException(status_code=400, detail="Invalid filename")
    session_dir = get_session_dir(request)
    path = os.path.join(session_dir, filename)
    if not os.path.isfile(path):
        raise HTTPException(status_code=404, detail="File not found")
    with open(path, encoding="utf-8") as f:
        return JSONResponse(json.load(f))


@router.patch("/api/samples/{filename}")
async def update_sample(filename: str, request: Request):
    """Persist updated audit state (e.g., resolved conflicts and chosen resolutions)."""
    if "/" in filename or "\\" in filename or ".." in filename:
        raise HTTPException(status_code=400, detail="Invalid filename")
    session_dir = get_session_dir(request)
    path = os.path.join(session_dir, filename)
    if not os.path.isfile(path):
        raise HTTPException(status_code=404, detail="File not found")
    try:
        data = await request.json()
    except Exception:
        raise HTTPException(status_code=400, detail="Invalid JSON body")
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    return JSONResponse({"ok": True})


# ── Frontend Page ────────────────────────────────────────────────────────────

@router.get("/")
async def main_page():
    with open("app/frontend/index.html", encoding="utf-8") as f:
        return HTMLResponse(content=f.read())


# ── Core Streaming 4-Agent Audit Helper ──────────────────────────────────────

def _stream_audit_response(
    request: Request,
    files_data_pre: list[tuple[str, bytes]],
    precedence_map: dict[str, int],
    playbook: str = "general",
    custom_rules: str = "",
) -> StreamingResponse:
    session_dir = get_session_dir(request)
    llm_client = _build_client_for_request(request)

    async def event_stream():
        try:
            yield _sse("phase", "Parsing multilingual documents & scanning security…")
            parsed_files = []
            for filename, content in files_data_pre:
                ext = pathlib.Path(filename).suffix.lower()
                if ext not in ALLOWED_EXTENSIONS:
                    yield _sse(
                        "error",
                        f"File type '{ext}' is not supported. Allowed: PDF, DOCX, TXT, and common code/config files.",
                    )
                    return

                override_rank = precedence_map.get(filename)
                doc = parse_document(filename, content, precedence_override=override_rank)

                scan = scan_input_text(doc.content)
                if not scan.is_valid:
                    yield _sse(
                        "error",
                        f"File '{filename}' failed security scan ({'; '.join(scan.reasons)}). Upload rejected.",
                    )
                    return

                parsed_files.append(
                    {
                        "filename": doc.filename,
                        "content": scan.sanitized_text,
                        "detected_language": doc.detected_language,
                        "doc_type": doc.doc_type,
                        "precedence_rank": doc.precedence_rank,
                        "char_count": doc.char_count,
                        "page_count": doc.page_count,
                        "is_scanned": doc.is_scanned,
                    }
                )

            loop = asyncio.get_event_loop()
            phase_queue: asyncio.Queue = asyncio.Queue()

            def on_phase(phase: str):
                loop.call_soon_threadsafe(phase_queue.put_nowait, ("phase", phase))

            def on_file(filename: str, done: int, total: int):
                payload = json.dumps({"filename": filename, "done": done, "total": total})
                loop.call_soon_threadsafe(phase_queue.put_nowait, ("file_progress", payload))

            def on_agent(step_dict: dict):
                payload = json.dumps(step_dict, ensure_ascii=False)
                loop.call_soon_threadsafe(phase_queue.put_nowait, ("agent_trace", payload))

            pipeline = CrossCheckPipeline(llm_client=llm_client)
            future = loop.run_in_executor(
                None,
                lambda: pipeline.run_audit(
                    parsed_files,
                    on_phase=on_phase,
                    on_file=on_file,
                    on_agent=on_agent,
                    playbook=playbook,
                    custom_rules=custom_rules,
                ),
            )

            while not future.done():
                try:
                    event_type, event_data = await asyncio.wait_for(phase_queue.get(), timeout=0.35)
                    yield _sse(event_type, event_data)
                except asyncio.TimeoutError:
                    continue

            # Flush any remaining queued events
            while not phase_queue.empty():
                event_type, event_data = phase_queue.get_nowait()
                yield _sse(event_type, event_data)

            audit_obj = await future
            result = audit_obj.model_dump()
            result.setdefault("metadata", {})["project_name"] = extract_project_name(result)
            result["_source_documents"] = {
                f["filename"]: f["content"][:80_000]
                for f in parsed_files
            }

            timestamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
            short_id = uuid.uuid4().hex[:6]
            share_id = uuid.uuid4().hex[:10]
            archive_filename = f"audit_{timestamp}_{short_id}.json"
            result["_share_id"] = share_id
            result["_archive_filename"] = archive_filename
            result = sanitize_result(result)
            archive_path = os.path.join(session_dir, archive_filename)
            with open(archive_path, "w", encoding="utf-8") as f:
                json.dump(result, f, ensure_ascii=False, indent=2)

            yield _sse("done", json.dumps(result, ensure_ascii=False))

        except Exception as e:
            yield _sse("error", f"Audit error: {e}")

    return StreamingResponse(event_stream(), media_type="text/event-stream")


@router.post("/api/audit")
@router.post("/generate_document")
async def run_audit_endpoint(
    request: Request,
    files: List[UploadFile] = File(...),
    language: str = Form("en"),
    precedence: Optional[str] = Form(None),
    playbook: str = Form("general"),
    custom_rules: str = Form(""),
):
    """Stream a 4-Agent CrossCheck conflict audit over uploaded project files."""
    session_id_header = request.headers.get("X-Session-Id", "default")
    if not _check_rate_limit(session_id_header):
        raise HTTPException(
            status_code=429,
            detail="Rate limit exceeded. Max 5 analyses per hour per session.",
        )

    files_data_pre: list[tuple[str, bytes]] = []
    for file in files:
        content = await file.read()
        files_data_pre.append((file.filename or "untitled.txt", content))

    if len(files_data_pre) > MAX_FILES:
        raise HTTPException(status_code=400, detail=f"Too many files. Maximum is {MAX_FILES} per request.")
    total_bytes = sum(len(c) for _, c in files_data_pre)
    for fname, content in files_data_pre:
        if len(content) > MAX_FILE_BYTES:
            raise HTTPException(status_code=400, detail=f"File '{fname}' exceeds the 10 MB size limit.")
    if total_bytes > MAX_TOTAL_BYTES:
        raise HTTPException(status_code=400, detail="Total upload size exceeds the 30 MB limit.")

    precedence_map: dict[str, int] = {}
    if precedence:
        try:
            raw_map = json.loads(precedence)
            if isinstance(raw_map, dict):
                precedence_map = {str(k): int(v) for k, v in raw_map.items()}
        except Exception:
            pass

    if custom_rules:
        rules_scan = scan_input_text(custom_rules, max_chars=4000)
        if not rules_scan.is_valid:
            raise HTTPException(
                status_code=400,
                detail=f"Custom policy rules failed security scan ({'; '.join(rules_scan.reasons)}).",
            )
        custom_rules = rules_scan.sanitized_text

    return _stream_audit_response(
        request,
        files_data_pre,
        precedence_map,
        playbook=playbook,
        custom_rules=custom_rules,
    )


@router.post("/api/audit/zip")
async def run_zip_audit_endpoint(
    request: Request,
    archive: UploadFile = File(...),
    playbook: str = Form("general"),
    custom_rules: str = Form(""),
):
    """Unpack a .zip project bundle in memory (max 10 supported files, 30 MB total) and stream a 4-Agent audit."""
    session_id_header = request.headers.get("X-Session-Id", "default")
    if not _check_rate_limit(session_id_header):
        raise HTTPException(
            status_code=429,
            detail="Rate limit exceeded. Max 5 analyses per hour per session.",
        )

    raw_zip = await archive.read()
    if len(raw_zip) > MAX_TOTAL_BYTES:
        raise HTTPException(status_code=400, detail="ZIP archive exceeds the 30 MB limit.")

    files_data_pre: list[tuple[str, bytes]] = []
    try:
        with zipfile.ZipFile(io.BytesIO(raw_zip)) as zf:
            for info in zf.infolist():
                if info.is_dir():
                    continue
                inner_name = pathlib.Path(info.filename).name
                if not inner_name or inner_name.startswith(".") or "__MACOSX" in info.filename:
                    continue
                ext = pathlib.Path(inner_name).suffix.lower()
                if ext not in ALLOWED_EXTENSIONS:
                    continue
                if info.file_size > MAX_FILE_BYTES:
                    raise HTTPException(status_code=400, detail=f"Archived file '{inner_name}' exceeds 10 MB.")
                content = zf.read(info.filename)
                files_data_pre.append((inner_name, content))
                if len(files_data_pre) >= MAX_FILES:
                    break
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=400, detail=f"Invalid ZIP archive: {e}")

    if not files_data_pre:
        raise HTTPException(status_code=400, detail="No supported documents found inside ZIP archive.")

    total_bytes = sum(len(c) for _, c in files_data_pre)
    if total_bytes > MAX_TOTAL_BYTES:
        raise HTTPException(status_code=400, detail="Extracted archive size exceeds the 30 MB limit.")

    if custom_rules:
        rules_scan = scan_input_text(custom_rules, max_chars=4000)
        if not rules_scan.is_valid:
            raise HTTPException(
                status_code=400,
                detail=f"Custom policy rules failed security scan ({'; '.join(rules_scan.reasons)}).",
            )
        custom_rules = rules_scan.sanitized_text

    return _stream_audit_response(
        request,
        files_data_pre,
        {},
        playbook=playbook,
        custom_rules=custom_rules,
    )


@router.post("/api/audit/demo/{bundle_id}")
async def run_demo_bundle_audit(bundle_id: str, request: Request):
    """Run a live CrossCheck audit on one of the built-in synthetic multilingual bundles."""
    if "/" in bundle_id or "\\" in bundle_id or ".." in bundle_id:
        raise HTTPException(status_code=400, detail="Invalid bundle ID")
    bdir = os.path.join(DEMO_BUNDLES_DIR, bundle_id)
    if not os.path.isdir(bdir):
        raise HTTPException(status_code=404, detail=f"Demo bundle '{bundle_id}' not found")

    playbook = "general"
    custom_rules = ""
    try:
        raw_body = await request.body()
        if raw_body:
            body_json = json.loads(raw_body)
            if isinstance(body_json, dict):
                playbook = str(body_json.get("playbook") or "general")
                custom_rules = str(body_json.get("custom_rules") or "")
    except Exception:
        pass

    if custom_rules:
        rules_scan = scan_input_text(custom_rules, max_chars=4000)
        if not rules_scan.is_valid:
            raise HTTPException(
                status_code=400,
                detail=f"Custom policy rules failed security scan ({'; '.join(rules_scan.reasons)}).",
            )
        custom_rules = rules_scan.sanitized_text

    files_data_pre: list[tuple[str, bytes]] = []
    for fn in sorted(os.listdir(bdir)):
        if fn == "manifest.json":
            continue
        fpath = os.path.join(bdir, fn)
        if os.path.isfile(fpath):
            with open(fpath, "rb") as f:
                files_data_pre.append((fn, f.read()))

    return _stream_audit_response(
        request,
        files_data_pre,
        {},
        playbook=playbook,
        custom_rules=custom_rules,
    )


@router.post("/api/amendment")
async def create_amendment_addendum(request: Request):
    """Generate a formal bilingual (EN + ZH) Contract Amendment Addendum from an AuditResult."""
    try:
        data = await request.json()
    except Exception:
        raise HTTPException(status_code=400, detail="Invalid JSON body")

    llm_client = _build_client_for_request(request)
    use_llm = bool(data.get("use_llm", True))
    addendum = generate_amendment_addendum(data, llm_client=llm_client, use_llm=use_llm)
    return JSONResponse(sanitize_result(addendum))


@router.post("/api/ocr")
async def ocr_scanned_document(request: Request):
    """Transcribe a scanned PDF or image document verbatim via Gemini multimodal Interactions API."""
    try:
        data = await request.json()
    except Exception:
        raise HTTPException(status_code=400, detail="Invalid JSON body")

    mime_type = str(data.get("mime_type") or "application/pdf")
    data_b64 = str(data.get("data_base64") or "").strip()
    filename = str(data.get("filename") or "scanned_document")
    if not data_b64:
        raise HTTPException(status_code=400, detail="Missing data_base64 payload.")

    llm_client = _build_client_for_request(request)
    if llm_client.config.provider != "gemini":
        raise HTTPException(status_code=400, detail="Scanned PDF/image OCR requires the Gemini provider.")
    if not llm_client.config.api_key:
        raise HTTPException(status_code=400, detail="Gemini API key is not configured.")

    content_type = "document" if mime_type == "application/pdf" else "image"
    prompt = (
        f"Transcribe all text from '{filename}' verbatim in its original language (EN/ZH/RU/KZ). "
        "Preserve page breaks, table rows, and numbers accurately. Output ONLY the transcribed text."
    )
    client = llm_client._get_gemini_client()
    for model in llm_client._gemini_candidate_models(llm_client._resolve_model()):
        try:
            interaction = client.interactions.create(
                model=model,
                input=[
                    {"type": content_type, "data": data_b64, "mime_type": mime_type},
                    {"type": "text", "text": prompt},
                ],
                store=False,
                timeout=60.0,
            )
            text = (getattr(interaction, "output_text", None) or "").strip()
            if text:
                return JSONResponse({"filename": filename, "text": text, "model": model})
        except Exception as exc:
            err_str = str(exc).lower()
            if any(tok in err_str for tok in ("503", "429", "service_unavailable", "high demand", "rate limit", "timeout")):
                continue
            raise HTTPException(status_code=500, detail=f"OCR failed: {exc}")
    raise HTTPException(status_code=503, detail="All Gemini models were temporarily unavailable for OCR.")


# ── Export Endpoints ─────────────────────────────────────────────────────────

@router.post("/export/pdf")
async def export_pdf(request: Request):
    """Generate a CJK/Cyrillic/Latin-safe PDF audit report."""
    try:
        data = await request.json()
    except Exception:
        raise HTTPException(status_code=400, detail="Invalid JSON body")

    language = data.get("_language", "en")
    try:
        pdf_bytes = generate_pdf(data, language=language)
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"PDF generation failed: {e}")

    return StreamingResponse(
        io.BytesIO(pdf_bytes),
        media_type="application/pdf",
        headers={"Content-Disposition": "attachment; filename=crosscheck_audit.pdf"},
    )


@router.post("/export/docx")
async def export_docx(request: Request):
    """Generate a CrossCheck DOCX audit report."""
    try:
        data = await request.json()
    except Exception:
        raise HTTPException(status_code=400, detail="Invalid JSON body")

    language = data.get("_language", "en")
    try:
        docx_bytes = generate_docx(data, language=language)
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"DOCX generation failed: {e}")

    return StreamingResponse(
        io.BytesIO(docx_bytes),
        media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        headers={"Content-Disposition": "attachment; filename=crosscheck_audit.docx"},
    )


# ── Grounded Follow-Up Q&A, Shareable Reports & Pilot Feedback ───────────────

@router.post("/api/ask")
async def ask_auditor_endpoint(request: Request):
    """Answer a follow-up question grounded in the audit report and source files."""
    try:
        data = await request.json()
    except Exception:
        raise HTTPException(status_code=400, detail="Invalid JSON body")

    question = str(data.get("question") or "").strip()
    if not question:
        raise HTTPException(status_code=400, detail="Question cannot be empty.")
    q_scan = scan_input_text(question, max_chars=1000)
    if not q_scan.is_valid:
        raise HTTPException(
            status_code=400,
            detail=f"Question failed security scan ({'; '.join(q_scan.reasons)}).",
        )
    question = q_scan.sanitized_text

    audit_data = data.get("audit_data")
    if not isinstance(audit_data, dict):
        raise HTTPException(status_code=400, detail="Missing audit_data object.")

    history = data.get("history") if isinstance(data.get("history"), list) else []
    llm_client = _build_client_for_request(request)
    try:
        res = answer_audit_question(question, audit_data, history=history, llm_client=llm_client)
        return JSONResponse(sanitize_result(res))
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Ask the Auditor failed: {exc}")


@router.post("/api/share/{filename}")
async def share_audit_report(filename: str, request: Request):
    """Publish a read-only shareable link for an archived or posted audit report."""
    if "/" in filename or "\\" in filename or ".." in filename:
        raise HTTPException(status_code=400, detail="Invalid filename")

    session_dir = get_session_dir(request)
    archive_path = os.path.join(session_dir, filename)
    audit_payload = None
    existing_session_share_id = ""
    if os.path.isfile(archive_path):
        with open(archive_path, encoding="utf-8") as f:
            audit_payload = json.load(f)
            if isinstance(audit_payload, dict):
                existing_session_share_id = str(audit_payload.get("_share_id") or "").strip()

    try:
        raw_body = await request.body()
        if raw_body:
            posted = json.loads(raw_body)
            if isinstance(posted, dict) and posted:
                audit_payload = posted
    except Exception:
        pass

    if not isinstance(audit_payload, dict) or not audit_payload:
        raise HTTPException(status_code=404, detail="Audit report not found")

    os.makedirs(SHARED_DIR, exist_ok=True)
    raw_sid = str(audit_payload.get("_share_id") or "").strip()
    share_id = raw_sid if re.match(r"^[A-Za-z0-9_-]{6,32}$", raw_sid) else uuid.uuid4().hex[:10]
    candidate_shared_path = os.path.join(SHARED_DIR, f"{share_id}.json")
    if os.path.isfile(candidate_shared_path) and existing_session_share_id != share_id:
        share_id = uuid.uuid4().hex[:10]
        candidate_shared_path = os.path.join(SHARED_DIR, f"{share_id}.json")
    audit_payload["_share_id"] = share_id
    if os.path.isfile(archive_path):
        with open(archive_path, "w", encoding="utf-8") as f:
            json.dump(audit_payload, f, ensure_ascii=False, indent=2)

    with open(candidate_shared_path, "w", encoding="utf-8") as f:
        json.dump(sanitize_result(audit_payload), f, ensure_ascii=False, indent=2)

    base = str(request.base_url).rstrip("/")
    return JSONResponse({
        "share_id": share_id,
        "share_url": f"{base}/?report={share_id}",
        "public": True,
    })


@router.get("/api/shared/{share_id}")
async def get_shared_audit_report(share_id: str):
    """Fetch a read-only publicly shared audit report by its share_id."""
    if not re.match(r"^[A-Za-z0-9_-]{6,32}$", share_id):
        raise HTTPException(status_code=400, detail="Invalid share ID")
    shared_path = os.path.join(SHARED_DIR, f"{share_id}.json")
    if not os.path.isfile(shared_path):
        raise HTTPException(status_code=404, detail="Shared report not found")
    with open(shared_path, encoding="utf-8") as f:
        payload = json.load(f)
    payload["_read_only_shared"] = True
    return JSONResponse(payload)


@router.post("/api/feedback")
async def submit_pilot_feedback(request: Request):
    """Record pilot user rating & feedback for real-world validation metrics."""
    try:
        data = await request.json()
    except Exception:
        raise HTTPException(status_code=400, detail="Invalid JSON body")

    try:
        rating = int(data.get("rating", 0))
    except Exception:
        rating = 0
    if rating < 1 or rating > 5:
        raise HTTPException(status_code=400, detail="Rating must be an integer between 1 and 5.")

    role = str(data.get("role") or "other").strip()[:40] or "other"
    comment = str(data.get("comment") or "").strip()[:1000]
    audit_id = str(data.get("audit_id") or "").strip()[:80]
    session_id = request.headers.get("X-Session-Id", "default")[:64]

    os.makedirs(os.path.dirname(FEEDBACK_FILE), exist_ok=True)
    entries: list[dict] = []
    if os.path.isfile(FEEDBACK_FILE):
        try:
            with open(FEEDBACK_FILE, encoding="utf-8") as f:
                loaded = json.load(f)
                if isinstance(loaded, list):
                    entries = loaded
        except Exception:
            entries = []

    entries.append({
        "audit_id": audit_id,
        "session_id": session_id,
        "rating": rating,
        "role": role,
        "comment": comment,
        "created_at": datetime.now(timezone.utc).isoformat(),
    })
    with open(FEEDBACK_FILE, "w", encoding="utf-8") as f:
        json.dump(entries, f, ensure_ascii=False, indent=2)

    return JSONResponse({"ok": True, "rating": rating})


@router.get("/api/stats/pilot")
async def get_pilot_stats():
    """Return aggregate pilot usage & satisfaction stats."""
    total_audits = 0
    if os.path.isdir(SAMPLES_DIR):
        for root, _, files in os.walk(SAMPLES_DIR):
            if os.path.abspath(root).startswith(os.path.abspath(SHARED_DIR)):
                continue
            total_audits += sum(1 for fn in files if fn.startswith("audit_") and fn.endswith(".json"))

    entries: list[dict] = []
    if os.path.isfile(FEEDBACK_FILE):
        try:
            with open(FEEDBACK_FILE, encoding="utf-8") as f:
                loaded = json.load(f)
                if isinstance(loaded, list):
                    entries = loaded
        except Exception:
            entries = []

    total_feedback = len(entries)
    avg_rating = round(sum(int(e.get("rating", 0)) for e in entries) / total_feedback, 2) if total_feedback else 0.0
    recent_feedback = [
        {
            "rating": e.get("rating"),
            "role": e.get("role", "other"),
            "comment": e.get("comment", ""),
            "created_at": e.get("created_at", ""),
        }
        for e in reversed(entries)
        if str(e.get("comment") or "").strip()
    ][:5]

    return JSONResponse({
        "total_audits": total_audits,
        "total_feedback": total_feedback,
        "avg_rating": avg_rating,
        "recent_feedback": recent_feedback,
    })
