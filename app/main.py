"""
main.py — Backend FastAPI untuk Aplikasi Citation Graph & Analisis Ko-sitasi SLR.
"""

from __future__ import annotations

import csv
import io
import os
import threading
from pathlib import Path
from typing import Any

from fastapi import FastAPI, File, Form, HTTPException, Query, UploadFile
from fastapi.responses import HTMLResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles

from app.extractor import (
    REF_FIELDS,
    ReferenceExtractor,
    load_extraction_outputs,
    parse_bibtex_text,
    parse_csv_studies,
    parse_doi_list_text,
    parse_ris_text,
    save_extraction_outputs,
)
from app.graph_analyzer import build_analysis, export_graphml

BASE_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = Path(os.environ.get("DATA_DIR", BASE_DIR / "data"))
CACHE_DIR = DATA_DIR / "cache"
PDF_DIR = DATA_DIR / "pdf"
STATIC_DIR = Path(__file__).resolve().parent / "static"

app = FastAPI(
    title="SLR Citation Graph & Co-Citation Analyzer",
    description="Ekstraksi referensi jurnal, graf hubungan paper-paper, dan analisis ko-sitasi tertinggi.",
    version="1.0.0",
)

app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

# In-memory state loaded from disk on startup
_STATE_LOCK = threading.Lock()
_STATE: dict[str, Any] = {
    "studies": [],
    "ref_rows": [],
    "job": {"running": False, "progress": 0, "total": 0, "message": "Siap", "error": ""},
}


def _load_initial_data() -> None:
    ref_rows, studies = load_extraction_outputs(DATA_DIR)
    if not studies:
        default_csv = DATA_DIR / "hasil_gabungan.csv"
        if default_csv.exists():
            studies = parse_csv_studies(default_csv)
    with _STATE_LOCK:
        _STATE["studies"] = studies
        _STATE["ref_rows"] = ref_rows


_load_initial_data()


def _run_extraction_job(studies: list[dict[str, str]], email: str = "", use_apis: bool = True) -> None:
    def on_progress(cur: int, total: int, msg: str) -> None:
        with _STATE_LOCK:
            _STATE["job"].update({"progress": cur, "total": total, "message": msg})

    try:
        extractor = ReferenceExtractor(
            cache_dir=CACHE_DIR,
            pdf_dir=PDF_DIR,
            email=email or os.environ.get("OPENALEX_EMAIL", ""),
        )
        long_rows, updated_studies = extractor.extract_for_corpus(
            studies,
            use_apis=use_apis,
            use_pdf_fallback=True,
            progress_cb=on_progress,
        )
        save_extraction_outputs(DATA_DIR, long_rows, updated_studies)
        with _STATE_LOCK:
            _STATE["studies"] = updated_studies
            _STATE["ref_rows"] = long_rows
            _STATE["job"] = {
                "running": False,
                "progress": len(updated_studies),
                "total": len(updated_studies),
                "message": f"Selesai: {len(long_rows)} tautan referensi dari {len(updated_studies)} studi.",
                "error": "",
            }
    except Exception as exc:
        with _STATE_LOCK:
            _STATE["job"] = {
                "running": False,
                "progress": 0,
                "total": len(studies),
                "message": "Ekstraksi gagal",
                "error": str(exc),
            }


@app.get("/", response_class=HTMLResponse)
def index() -> HTMLResponse:
    html_path = STATIC_DIR / "index.html"
    return HTMLResponse(html_path.read_text(encoding="utf-8"))


@app.get("/api/health")
def health() -> dict[str, Any]:
    with _STATE_LOCK:
        return {
            "status": "ok",
            "studies": len(_STATE["studies"]),
            "ref_links": len(_STATE["ref_rows"]),
        }


@app.get("/api/graph")
def get_graph(
    mode: str = Query("cocitation_ref", pattern="^(cocitation_ref|cocitation_journal|coupling|direct)$"),
    min_citations: int = Query(2, ge=1, le=50),
    min_cocitation: int = Query(2, ge=1, le=50),
    min_coupling: int = Query(2, ge=1, le=50),
    max_nodes: int = Query(150, ge=10, le=500),
    keyword: str = Query(""),
) -> dict[str, Any]:
    with _STATE_LOCK:
        ref_rows = list(_STATE["ref_rows"])
        studies = list(_STATE["studies"])
    return build_analysis(
        ref_rows=ref_rows,
        studies=studies,
        mode=mode,
        min_citations=min_citations,
        min_cocitation=min_cocitation,
        min_coupling=min_coupling,
        max_nodes=max_nodes,
        keyword_filter=keyword,
    )


@app.get("/api/studies")
def get_studies() -> dict[str, Any]:
    with _STATE_LOCK:
        studies = list(_STATE["studies"])
        ref_rows = list(_STATE["ref_rows"])
    counts: dict[str, int] = {}
    for r in ref_rows:
        sid = r.get("study_id", "")
        counts[sid] = counts.get(sid, 0) + 1
    out = []
    for s in studies:
        item = dict(s)
        if "ref_count" not in item or not item["ref_count"]:
            item["ref_count"] = counts.get(item.get("study_id", ""), 0)
        out.append(item)
    return {"total": len(out), "studies": out}


@app.get("/api/references")
def get_references(limit: int = Query(200, ge=1, le=2000), q: str = Query("")) -> dict[str, Any]:
    with _STATE_LOCK:
        rows = list(_STATE["ref_rows"])
    if q.strip():
        ql = q.strip().lower()
        rows = [
            r for r in rows
            if ql in (r.get("ref_title", "") + " " + r.get("ref_journal", "") + " " + r.get("study_title", "")).lower()
        ]
    return {"total": len(rows), "rows": rows[:limit]}


@app.get("/api/extract/status")
def extract_status() -> dict[str, Any]:
    with _STATE_LOCK:
        return dict(_STATE["job"])


@app.post("/api/extract")
def start_extract(
    email: str = Form(""),
    use_apis: bool = Form(True),
) -> dict[str, Any]:
    with _STATE_LOCK:
        if _STATE["job"]["running"]:
            raise HTTPException(status_code=409, detail="Proses ekstraksi sedang berjalan.")
        studies = list(_STATE["studies"])
        if not studies:
            default_csv = DATA_DIR / "hasil_gabungan.csv"
            if default_csv.exists():
                studies = parse_csv_studies(default_csv)
        if not studies:
            raise HTTPException(status_code=400, detail="Belum ada daftar studi untuk diekstrak.")
        _STATE["job"] = {
            "running": True,
            "progress": 0,
            "total": len(studies),
            "message": "Memulai ekstraksi referensi...",
            "error": "",
        }
    t = threading.Thread(target=_run_extraction_job, args=(studies, email, use_apis), daemon=True)
    t.start()
    return {"started": True, "total": len(studies)}


@app.post("/api/upload")
async def upload_corpus(
    file: UploadFile | None = File(None),
    text_input: str = Form(""),
    email: str = Form(""),
    extract_now: bool = Form(True),
) -> dict[str, Any]:
    studies: list[dict[str, str]] = []
    if file is not None and file.filename:
        raw_bytes = await file.read()
        content = raw_bytes.decode("utf-8-sig", errors="replace")
        ext = Path(file.filename).suffix.lower()
        if ext == ".csv":
            tmp_path = DATA_DIR / "_uploaded_corpus.csv"
            tmp_path.write_text(content, encoding="utf-8-sig")
            studies = parse_csv_studies(tmp_path)
        elif ext == ".ris":
            studies = parse_ris_text(content)
        elif ext in (".bib", ".bibtex"):
            studies = parse_bibtex_text(content)
        else:
            studies = parse_doi_list_text(content)
    elif text_input.strip():
        txt = text_input.strip()
        if "@" in txt and "{" in txt:
            studies = parse_bibtex_text(txt)
        elif "TY  -" in txt:
            studies = parse_ris_text(txt)
        else:
            studies = parse_doi_list_text(txt)

    if not studies:
        raise HTTPException(status_code=400, detail="Tidak ditemukan data paper/DOI yang valid.")

    with _STATE_LOCK:
        _STATE["studies"] = studies
        _STATE["ref_rows"] = []

    if extract_now:
        with _STATE_LOCK:
            if _STATE["job"]["running"]:
                raise HTTPException(status_code=409, detail="Ekstraksi lain sedang berjalan.")
            _STATE["job"] = {
                "running": True,
                "progress": 0,
                "total": len(studies),
                "message": "Memulai ekstraksi referensi untuk dataset baru...",
                "error": "",
            }
        t = threading.Thread(target=_run_extraction_job, args=(studies, email, True), daemon=True)
        t.start()

    return {"uploaded_studies": len(studies), "extracting": extract_now}


@app.post("/api/reset-default")
def reset_default() -> dict[str, Any]:
    default_csv = DATA_DIR / "hasil_gabungan.csv"
    if not default_csv.exists():
        raise HTTPException(status_code=404, detail="Dataset bawaan hasil_gabungan.csv tidak ditemukan.")
    ref_rows, studies = load_extraction_outputs(DATA_DIR)
    if not studies:
        studies = parse_csv_studies(default_csv)
    with _STATE_LOCK:
        _STATE["studies"] = studies
        _STATE["ref_rows"] = ref_rows
    return {"studies": len(studies), "ref_links": len(ref_rows)}


@app.get("/api/export/csv/{kind}")
def export_csv(kind: str) -> StreamingResponse:
    with _STATE_LOCK:
        ref_rows = list(_STATE["ref_rows"])
        studies = list(_STATE["studies"])

    buf = io.StringIO()
    if kind == "studi_referensi":
        w = csv.DictWriter(buf, fieldnames=REF_FIELDS, extrasaction="ignore")
        w.writeheader()
        w.writerows(ref_rows)
        filename = "studi_referensi.csv"
    else:
        analysis = build_analysis(ref_rows=ref_rows, studies=studies, mode="cocitation_ref", min_citations=1, min_cocitation=1)
        rankings = analysis["rankings"]
        mapping = {
            "top_journals": ("ranking_jurnal_kositasi.csv", rankings["top_cocited_journals"]),
            "top_journal_pairs": ("pasangan_jurnal_kositasi.csv", rankings["top_journal_pairs"]),
            "top_references": ("ranking_referensi_kositasi.csv", rankings["top_cocited_references"]),
            "top_reference_pairs": ("pasangan_referensi_kositasi.csv", rankings["top_reference_pairs"]),
            "top_coupled_papers": ("pasangan_paper_kopling.csv", rankings["top_coupled_papers"]),
        }
        if kind not in mapping:
            raise HTTPException(status_code=404, detail="Jenis ekspor tidak dikenal.")
        filename, rows = mapping[kind]
        if rows:
            w = csv.DictWriter(buf, fieldnames=list(rows[0].keys()))
            w.writeheader()
            w.writerows(rows)

    csv_bytes = ("\ufeff" + buf.getvalue()).encode("utf-8")
    return StreamingResponse(
        io.BytesIO(csv_bytes),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@app.get("/api/export/graphml")
def export_graphml_endpoint(
    mode: str = Query("cocitation_ref", pattern="^(cocitation_ref|cocitation_journal|coupling|direct)$"),
    min_citations: int = Query(2, ge=1, le=50),
    min_cocitation: int = Query(2, ge=1, le=50),
    min_coupling: int = Query(2, ge=1, le=50),
    max_nodes: int = Query(150, ge=10, le=500),
    keyword: str = Query(""),
) -> Response:
    with _STATE_LOCK:
        ref_rows = list(_STATE["ref_rows"])
        studies = list(_STATE["studies"])
    analysis = build_analysis(
        ref_rows=ref_rows,
        studies=studies,
        mode=mode,
        min_citations=min_citations,
        min_cocitation=min_cocitation,
        min_coupling=min_coupling,
        max_nodes=max_nodes,
        keyword_filter=keyword,
    )
    xml_str = export_graphml(analysis)
    return Response(
        content=xml_str,
        media_type="application/xml",
        headers={"Content-Disposition": f'attachment; filename="slr_{mode}.graphml"'},
    )
