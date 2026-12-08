"""
extractor.py — Ekstraksi referensi studi SLR dari OpenAlex, Crossref, Semantic Scholar, dan PDF.

Sesuai alur Tahap 6 pada materi Analisis Bibliometrik Berbasis Graf untuk SLR:
1. OpenAlex (berdasarkan DOI / judul) + resolusi metadata referenced_works
2. Crossref (pelengkap / fallback berbasis DOI)
3. Semantic Scholar (pelengkap)
4. Ekstraksi dari file PDF (PyMuPDF) jika referensi tidak tersedia di API

Menghasilkan tabel panjang studi–referensi (studi_referensi.csv) dengan identitas unik
(DOI ternormalisasi, ID OpenAlex, atau judul+tahun ternormalisasi).
"""

from __future__ import annotations

import csv
import hashlib
import json
import os
import re
import time
from pathlib import Path
from typing import Any, Callable
from urllib.parse import quote

import fitz  # PyMuPDF
import requests

OPENALEX_BASE = "https://api.openalex.org/works"
CROSSREF_BASE = "https://api.crossref.org/works"
S2_PAPER_BASE = "https://api.semanticscholar.org/graph/v1/paper"


def norm_doi(doi: str | None) -> str:
    if not doi:
        return ""
    d = str(doi).strip().lower()
    d = re.sub(r"^(https?://(dx\.)?doi\.org/|doi:\s*)", "", d)
    d = d.rstrip(".,;)>] ")
    return d if d.startswith("10.") and "/" in d else ""


def norm_text(text: str | None) -> str:
    return re.sub(r"[^a-z0-9]", "", (text or "").lower())


def norm_journal_name(name: str | None) -> str:
    if not name:
        return ""
    cleaned = re.sub(r"\s+", " ", str(name)).strip(" .,;:")
    if not cleaned:
        return ""
    # Normalize inconsistent casing (e.g., "Remote sensing" vs "Remote Sensing")
    # Keep acronyms uppercase if already uppercase
    words = cleaned.split(" ")
    minor = {"of", "and", "in", "on", "for", "the", "to", "a", "an", "with", "at", "by", "from"}
    normalized = []
    for idx, w in enumerate(words):
        if w.isupper() and len(w) >= 2:
            normalized.append(w)
        elif idx > 0 and w.lower() in minor:
            normalized.append(w.lower())
        elif any(c.isupper() for c in w[1:]):
            # Preserve mixed-case acronyms like Plos / PloS / IEEE / Remote
            normalized.append(w)
        else:
            normalized.append(w.capitalize())
    return " ".join(normalized)


def short_openalex_id(oa_id: str | None) -> str:
    if not oa_id:
        return ""
    s = str(oa_id).strip()
    if "/" in s:
        s = s.rstrip("/").split("/")[-1]
    return s


def canonical_ref_id(
    doi: str = "",
    oa_id: str = "",
    title: str = "",
    year: str = "",
    raw: str = "",
) -> str:
    d = norm_doi(doi)
    if d:
        return f"doi:{d}"
    oa = short_openalex_id(oa_id)
    if oa:
        return f"oa:{oa}"
    nt = norm_text(title)
    if nt:
        return f"norm:{nt[:90]}_{year or ''}"
    nr = norm_text(raw)[:90]
    return f"raw:{hashlib.md5((nr or 'unknown').encode()).hexdigest()[:12]}"


class DiskCache:
    """Simple JSON disk cache for API responses."""

    def __init__(self, cache_dir: Path):
        self.cache_dir = Path(cache_dir)
        self.cache_dir.mkdir(parents=True, exist_ok=True)

    def _path(self, key: str) -> Path:
        h = hashlib.md5(key.encode("utf-8")).hexdigest()
        return self.cache_dir / f"{h}.json"

    def get(self, key: str) -> Any | None:
        p = self._path(key)
        if p.exists():
            try:
                return json.loads(p.read_text(encoding="utf-8"))
            except Exception:
                return None
        return None

    def put(self, key: str, value: Any) -> None:
        p = self._path(key)
        p.write_text(json.dumps(value, ensure_ascii=False), encoding="utf-8")


# ---------------------------------------------------------------------------
# Input Parsers (CSV, RIS, BibTeX, DOI list)
# ---------------------------------------------------------------------------
def parse_csv_studies(csv_path: Path | str) -> list[dict[str, str]]:
    path = Path(csv_path)
    studies: list[dict[str, str]] = []
    with path.open("r", encoding="utf-8-sig", newline="") as f:
        reader = csv.DictReader(f)
        for idx, row in enumerate(reader, 1):
            lower_map = {k.strip().lower(): (v or "").strip() for k, v in row.items() if k}
            title = lower_map.get("title") or lower_map.get("document title") or lower_map.get("ti") or ""
            doi = norm_doi(lower_map.get("doi") or lower_map.get("do") or "")
            year = (lower_map.get("year") or lower_map.get("py") or "")[:4]
            journal = norm_journal_name(
                lower_map.get("journal") or lower_map.get("source title") or lower_map.get("t2") or ""
            )
            authors = lower_map.get("authors") or lower_map.get("au") or ""
            abstract = lower_map.get("abstract") or lower_map.get("ab") or ""
            keywords = lower_map.get("keywords") or lower_map.get("kw") or ""
            source = lower_map.get("source") or "CSV"
            if not title and not doi:
                continue
            sid = f"S{idx:03d}"
            studies.append(
                {
                    "study_id": sid,
                    "title": title,
                    "doi": doi,
                    "year": year,
                    "journal": journal,
                    "authors": authors,
                    "abstract": abstract,
                    "keywords": keywords,
                    "source": source,
                }
            )
    return studies


def parse_ris_text(text: str) -> list[dict[str, str]]:
    studies: list[dict[str, str]] = []
    current: dict[str, Any] = {"authors": [], "keywords": []}
    for line in text.splitlines():
        m = re.match(r"^([A-Z0-9]{2})\s{1,2}-\s*(.*)$", line.rstrip())
        if not m:
            continue
        tag, val = m.group(1), m.group(2).strip()
        if tag == "ER":
            if current.get("title") or current.get("doi"):
                idx = len(studies) + 1
                studies.append(
                    {
                        "study_id": f"S{idx:03d}",
                        "title": current.get("title", ""),
                        "doi": norm_doi(current.get("doi", "")),
                        "year": str(current.get("year", ""))[:4],
                        "journal": norm_journal_name(current.get("journal", "")),
                        "authors": "; ".join(current.get("authors", [])),
                        "abstract": current.get("abstract", ""),
                        "keywords": "; ".join(current.get("keywords", [])),
                        "source": "RIS",
                    }
                )
            current = {"authors": [], "keywords": []}
        elif tag in ("TI", "T1"):
            current["title"] = val
        elif tag in ("AU", "A1"):
            current["authors"].append(val)
        elif tag in ("PY", "Y1"):
            ym = re.search(r"(19|20)\d{2}", val)
            if ym:
                current["year"] = ym.group(0)
        elif tag in ("T2", "JO", "JF", "J2"):
            if not current.get("journal"):
                current["journal"] = val
        elif tag == "DO":
            current["doi"] = val
        elif tag == "AB":
            current["abstract"] = val
        elif tag == "KW":
            current["keywords"].append(val)
    if current.get("title") or current.get("doi"):
        idx = len(studies) + 1
        studies.append(
            {
                "study_id": f"S{idx:03d}",
                "title": current.get("title", ""),
                "doi": norm_doi(current.get("doi", "")),
                "year": str(current.get("year", ""))[:4],
                "journal": norm_journal_name(current.get("journal", "")),
                "authors": "; ".join(current.get("authors", [])),
                "abstract": current.get("abstract", ""),
                "keywords": "; ".join(current.get("keywords", [])),
                "source": "RIS",
            }
        )
    return studies


def parse_bibtex_text(text: str) -> list[dict[str, str]]:
    studies: list[dict[str, str]] = []
    entries = re.split(r"(?=@\w+\s*\{)", text)
    for entry in entries:
        entry = entry.strip()
        if not entry.startswith("@"):
            continue
        fields: dict[str, str] = {}
        for fm in re.finditer(r"(\w+)\s*=\s*(?:\{((?:[^{}]|\{[^{}]*\})*)\}|\"([^\"]*)\"|(\d{4}))", entry, re.S):
            key = fm.group(1).lower()
            val = fm.group(2) or fm.group(3) or fm.group(4) or ""
            val = re.sub(r"\s+", " ", val).strip()
            fields[key] = val
        title = fields.get("title", "").strip("{}")
        doi = norm_doi(fields.get("doi", ""))
        if not title and not doi:
            continue
        idx = len(studies) + 1
        studies.append(
            {
                "study_id": f"S{idx:03d}",
                "title": title,
                "doi": doi,
                "year": (fields.get("year", ""))[:4],
                "journal": norm_journal_name(fields.get("journal") or fields.get("booktitle") or ""),
                "authors": fields.get("author", "").replace(" and ", "; "),
                "abstract": fields.get("abstract", ""),
                "keywords": fields.get("keywords", "").replace(",", ";"),
                "source": "BibTeX",
            }
        )
    return studies


def parse_doi_list_text(text: str) -> list[dict[str, str]]:
    studies: list[dict[str, str]] = []
    seen = set()
    for line in re.split(r"[\r\n,;]+", text):
        d = norm_doi(line)
        if d and d not in seen:
            seen.add(d)
            idx = len(studies) + 1
            studies.append(
                {
                    "study_id": f"S{idx:03d}",
                    "title": d,
                    "doi": d,
                    "year": "",
                    "journal": "",
                    "authors": "",
                    "abstract": "",
                    "keywords": "",
                    "source": "DOI",
                }
            )
    return studies


# ---------------------------------------------------------------------------
# PDF Reference Extraction Fallback
# ---------------------------------------------------------------------------
def _extract_references_section(full_text: str) -> str:
    """Locate the References / Bibliography section from extracted PDF text."""
    lines = full_text.splitlines()
    heading_re = re.compile(
        r"^\s*(?:\d+\.?\s*)?(references|bibliography|literature\s+cited|works\s+cited)\s*$",
        re.I,
    )
    start_idx = None
    # Search from bottom half first so we don't hit TOC mentions
    for i in range(len(lines) - 1, -1, -1):
        if heading_re.match(lines[i].strip()):
            start_idx = i + 1
            break
    if start_idx is None:
        m = re.search(r"\n\s*(References|REFERENCES|Bibliography)\s*\n", full_text)
        if m:
            return full_text[m.end() :]
        return ""
    body = "\n".join(lines[start_idx:])
    # Stop if Appendix / Supporting Information follows
    end_m = re.search(
        r"\n\s*(Appendix|Supporting\s+Information|Acknowledgments?|Author\s+Contributions?)\s*\n",
        body,
        re.I,
    )
    if end_m and end_m.start() > 200:
        body = body[: end_m.start()]
    return body


def _clean_pdf_ref_text(section_text: str) -> list[str]:
    """Repair line-wrapped DOIs/lines and split into individual reference strings."""
    # Remove common page footers/headers like "PLOS ONE | https://doi.org/..." at end of PLOS PDF
    text = re.sub(r"https?://doi\.\s*org/", "https://doi.org/", section_text)
    text = re.sub(r"doi:\s*\n\s*", "doi:", text, flags=re.I)
    # Join broken lines inside DOIs
    text = re.sub(r"(10\.\d{4,9}/[^\s]+)-\s*\n\s*([^\s]+)", r"\1-\2", text)
    text = re.sub(r"(10\.\d{4,9}/)\s*\n\s*([^\s]+)", r"\1\2", text)

    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    # Filter obvious page-number lines like "22 / 22"
    lines = [ln for ln in lines if not re.match(r"^\d+\s*/\s*\d+$", ln)]

    # Try numbered entries: "1." on own line or "1. Author..." or "[1] Author..."
    entries: list[str] = []
    cur: list[str] = []
    num_start = re.compile(r"^(?:\[\d{1,3}\]|\d{1,3}\.)(?:\s+|$)")
    numbered_hits = sum(1 for ln in lines if num_start.match(ln))

    if numbered_hits >= 5:
        for ln in lines:
            if num_start.match(ln):
                if cur:
                    entries.append(" ".join(cur))
                cleaned_ln = num_start.sub("", ln).strip()
                cur = [cleaned_ln] if cleaned_ln else []
            else:
                if cur:
                    cur.append(ln)
                elif ln:
                    cur = [ln]
        if cur:
            entries.append(" ".join(cur))
    else:
        # Fallback: split by lines ending with year/page/DOI followed by capitalized author line
        for ln in lines:
            if cur and re.match(r"^[A-Z][a-zA-Z\-]+,\s*[A-Z]", ln) and len(" ".join(cur)) > 40:
                entries.append(" ".join(cur))
                cur = [ln]
            else:
                cur.append(ln)
        if cur:
            entries.append(" ".join(cur))

    return [e.strip() for e in entries if len(e.strip()) >= 25]


def _parse_raw_citation(raw: str) -> dict[str, str]:
    """Extract DOI, year, title, authors, and journal heuristically from a raw citation."""
    doi_m = re.search(r"(10\.\d{4,9}/[^\s,;)\]>\"']+)", raw)
    doi = norm_doi(doi_m.group(1)) if doi_m else ""

    year_m = re.search(r"\b(19\d{2}|20[0-2]\d)\b", raw)
    year = year_m.group(1) if year_m else ""

    # Title in quotes "..." or “...”
    title = ""
    qm = re.search(r'[“"]([^”"]{10,300})[”"]', raw)
    if qm:
        title = qm.group(1).strip(" .,")
        after_quote = raw[qm.end() :].strip(" .,:")
        # Journal often appears right after quoted title before volume/year
        jm = re.match(r"([A-Za-z][^.;(\d]{3,90})", after_quote)
        journal = norm_journal_name(jm.group(1)) if jm else ""
        authors = raw[: qm.start()].strip(" .,")
    else:
        # Split sentences after year or first period
        parts = [p.strip() for p in re.split(r"\.\s+", raw) if p.strip()]
        authors = parts[0] if parts else ""
        title = parts[1] if len(parts) > 1 else raw[:140]
        journal = norm_journal_name(parts[2].split(",")[0]) if len(parts) > 2 else ""

    if len(authors) > 120:
        authors = authors[:117] + "..."
    if len(journal) > 90:
        journal = journal[:90]

    return {
        "ref_doi": doi,
        "ref_year": year,
        "ref_title": title or raw[:140],
        "ref_journal": journal,
        "ref_authors": authors,
        "raw_citation": raw,
    }


def extract_references_from_pdf(pdf_path: Path) -> list[dict[str, Any]]:
    """Extract parsed reference records from a local PDF file using PyMuPDF."""
    doc = fitz.open(pdf_path)
    full_text = "\n".join(page.get_text("text") for page in doc)
    doc.close()
    section = _extract_references_section(full_text)
    if not section:
        return []
    raw_entries = _clean_pdf_ref_text(section)
    results = []
    for raw in raw_entries:
        parsed = _parse_raw_citation(raw)
        ref_id = canonical_ref_id(
            doi=parsed["ref_doi"],
            title=parsed["ref_title"],
            year=parsed["ref_year"],
            raw=raw,
        )
        results.append(
            {
                "ref_id": ref_id,
                "ref_title": parsed["ref_title"],
                "ref_year": parsed["ref_year"],
                "ref_journal": parsed["ref_journal"],
                "ref_authors": parsed["ref_authors"],
                "ref_doi": parsed["ref_doi"],
                "ref_openalex_id": "",
                "ref_source": "PDF",
                "ref_cited_by_count": 0,
                "raw_citation": parsed["raw_citation"],
            }
        )
    return results


def find_matching_pdf(study: dict[str, str], pdf_dir: Path) -> Path | None:
    if not pdf_dir.exists():
        return None
    doi = norm_doi(study.get("doi", ""))
    if doi:
        doi_slug = re.sub(r"[^a-z0-9]", "", doi)
        for p in pdf_dir.glob("*.pdf"):
            if doi_slug and doi_slug in re.sub(r"[^a-z0-9]", "", p.stem.lower()):
                return p
    title_slug = norm_text(study.get("title", ""))[:30]
    if title_slug:
        for p in pdf_dir.glob("*.pdf"):
            if title_slug in norm_text(p.stem):
                return p
    return None


# ---------------------------------------------------------------------------
# API Reference Extraction (OpenAlex -> Crossref -> Semantic Scholar)
# ---------------------------------------------------------------------------
class ReferenceExtractor:
    """Multi-source reference extractor with disk caching and normalization."""

    def __init__(
        self,
        cache_dir: Path,
        pdf_dir: Path | None = None,
        email: str = "",
        s2_api_key: str = "",
        openalex_api_key: str = "",
    ):
        self.cache = DiskCache(cache_dir)
        self.pdf_dir = Path(pdf_dir) if pdf_dir else None
        self.email = email or os.environ.get("OPENALEX_EMAIL", "")
        self.s2_api_key = s2_api_key or os.environ.get("S2_API_KEY", "")
        self.openalex_api_key = openalex_api_key or os.environ.get("OPENALEX_API_KEY", "")
        self.session = requests.Session()
        ua_email = self.email or "slr-citation-graph@example.org"
        self.session.headers["User-Agent"] = f"slr-citation-graph/1.0 (mailto:{ua_email})"

    def _get_json(self, url: str, params: dict | None = None, headers: dict | None = None,
                  cache_key: str | None = None, pause: float = 0.12) -> Any | None:
        if cache_key:
            cached = self.cache.get(cache_key)
            if cached is not None:
                return cached
        for attempt in range(4):
            try:
                resp = self.session.get(url, params=params, headers=headers, timeout=30)
                if resp.status_code == 200:
                    data = resp.json()
                    if cache_key:
                        self.cache.put(cache_key, data)
                    time.sleep(pause)
                    return data
                if resp.status_code == 404:
                    if cache_key:
                        self.cache.put(cache_key, {"_not_found": True})
                    return None
                if resp.status_code == 429 or resp.status_code >= 500:
                    time.sleep(2 ** attempt)
                    continue
                return None
            except requests.RequestException:
                time.sleep(1.5 * (attempt + 1))
        return None

    def _fetch_openalex_work(self, study: dict[str, str]) -> dict | None:
        doi = norm_doi(study.get("doi", ""))
        params: dict[str, Any] = {
            "select": "id,doi,title,publication_year,primary_location,authorships,referenced_works,cited_by_count"
        }
        if self.email:
            params["mailto"] = self.email
        if self.openalex_api_key:
            params["api_key"] = self.openalex_api_key

        if doi:
            key = f"oa_work_doi:{doi}"
            data = self._get_json(f"{OPENALEX_BASE}/https://doi.org/{quote(doi, safe='')}",
                                  params=params, cache_key=key)
            if data and not data.get("_not_found"):
                return data

        title = (study.get("title") or "").strip()
        if title:
            key = f"oa_work_title:{norm_text(title)[:80]}"
            search_params = dict(params)
            search_params["search"] = title
            search_params["per-page"] = 3
            data = self._get_json(OPENALEX_BASE, params=search_params, cache_key=key)
            if data and data.get("results"):
                target_norm = norm_text(title)
                for w in data["results"]:
                    if norm_text(w.get("title")) == target_norm:
                        return w
        return None

    def _resolve_openalex_refs(self, oa_ids: list[str]) -> dict[str, dict[str, Any]]:
        """Batch-resolve OpenAlex referenced_works IDs into rich metadata."""
        resolved: dict[str, dict[str, Any]] = {}
        missing_ids: list[str] = []
        for raw_id in oa_ids:
            sid = short_openalex_id(raw_id)
            if not sid:
                continue
            cached = self.cache.get(f"oa_ref_meta:{sid}")
            if cached is not None:
                resolved[sid] = cached
            else:
                missing_ids.append(sid)

        for i in range(0, len(missing_ids), 50):
            batch = missing_ids[i : i + 50]
            filter_val = "|".join(f"https://openalex.org/{sid}" for sid in batch)
            params: dict[str, Any] = {
                "filter": f"openalex:{filter_val}",
                "per-page": 50,
                "select": "id,doi,title,publication_year,primary_location,authorships,cited_by_count",
            }
            if self.email:
                params["mailto"] = self.email
            if self.openalex_api_key:
                params["api_key"] = self.openalex_api_key
            data = self._get_json(OPENALEX_BASE, params=params, cache_key=None, pause=0.12)
            if not data:
                continue
            for w in data.get("results", []):
                sid = short_openalex_id(w.get("id"))
                if not sid:
                    continue
                loc = w.get("primary_location") or {}
                src = loc.get("source") or {}
                journal = norm_journal_name(src.get("display_name") or "")
                authors = "; ".join(
                    (a.get("author") or {}).get("display_name", "")
                    for a in (w.get("authorships") or [])[:5]
                    if (a.get("author") or {}).get("display_name")
                )
                meta = {
                    "ref_openalex_id": sid,
                    "ref_doi": norm_doi(w.get("doi")),
                    "ref_title": w.get("title") or "",
                    "ref_year": str(w.get("publication_year") or ""),
                    "ref_journal": journal,
                    "ref_authors": authors,
                    "ref_cited_by_count": int(w.get("cited_by_count") or 0),
                }
                self.cache.put(f"oa_ref_meta:{sid}", meta)
                resolved[sid] = meta
        return resolved

    def _fetch_crossref_refs(self, doi: str) -> list[dict[str, Any]]:
        if not doi:
            return []
        data = self._get_json(
            f"{CROSSREF_BASE}/{quote(doi, safe='')}",
            cache_key=f"crossref_work:{doi}",
            pause=0.15,
        )
        if not data or data.get("_not_found"):
            return []
        msg = data.get("message") or {}
        refs = msg.get("reference") or []
        out: list[dict[str, Any]] = []
        for r in refs:
            r_doi = norm_doi(r.get("DOI"))
            r_title = (r.get("article-title") or r.get("volume-title") or "").strip()
            r_journal = norm_journal_name(r.get("journal-title") or r.get("series-title") or "")
            r_year = str(r.get("year") or "")[:4]
            r_author = (r.get("author") or "").strip()
            raw = (r.get("unstructured") or "").strip()
            if not r_title and raw:
                parsed = _parse_raw_citation(raw)
                r_title = parsed["ref_title"]
                r_journal = r_journal or parsed["ref_journal"]
                r_year = r_year or parsed["ref_year"]
                r_author = r_author or parsed["ref_authors"]
                r_doi = r_doi or parsed["ref_doi"]
            if not (r_doi or r_title or raw):
                continue
            out.append(
                {
                    "ref_id": canonical_ref_id(doi=r_doi, title=r_title, year=r_year, raw=raw),
                    "ref_title": r_title or raw[:140],
                    "ref_year": r_year,
                    "ref_journal": r_journal,
                    "ref_authors": r_author,
                    "ref_doi": r_doi,
                    "ref_openalex_id": "",
                    "ref_source": "Crossref",
                    "ref_cited_by_count": 0,
                    "raw_citation": raw,
                }
            )
        return out

    def _fetch_s2_refs(self, doi: str) -> list[dict[str, Any]]:
        if not doi:
            return []
        headers = {"x-api-key": self.s2_api_key} if self.s2_api_key else None
        data = self._get_json(
            f"{S2_PAPER_BASE}/DOI:{quote(doi, safe='')}/references",
            params={"fields": "paperId,externalIds,title,year,venue,authors,citationCount", "limit": 500},
            headers=headers,
            cache_key=f"s2_refs:{doi}",
            pause=0.5,
        )
        if not data or data.get("_not_found"):
            return []
        out: list[dict[str, Any]] = []
        for item in data.get("data") or []:
            cp = item.get("citedPaper") or {}
            if not cp:
                continue
            ext = cp.get("externalIds") or {}
            r_doi = norm_doi(ext.get("DOI"))
            r_title = (cp.get("title") or "").strip()
            r_year = str(cp.get("year") or "")
            r_journal = norm_journal_name(cp.get("venue") or "")
            r_authors = "; ".join(a.get("name", "") for a in (cp.get("authors") or [])[:5] if a.get("name"))
            if not (r_doi or r_title):
                continue
            out.append(
                {
                    "ref_id": canonical_ref_id(doi=r_doi, title=r_title, year=r_year),
                    "ref_title": r_title,
                    "ref_year": r_year,
                    "ref_journal": r_journal,
                    "ref_authors": r_authors,
                    "ref_doi": r_doi,
                    "ref_openalex_id": "",
                    "ref_source": "Semantic Scholar",
                    "ref_cited_by_count": int(cp.get("citationCount") or 0),
                    "raw_citation": "",
                }
            )
        return out

    def extract_for_corpus(
        self,
        studies: list[dict[str, str]],
        use_apis: bool = True,
        use_pdf_fallback: bool = True,
        progress_cb: Callable[[int, int, str], None] | None = None,
    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        """
        Extract references for every study in the corpus.

        Returns (long_ref_rows, updated_studies).
        """
        long_rows: list[dict[str, Any]] = []
        updated_studies: list[dict[str, Any]] = []
        oa_work_map: dict[str, dict] = {}
        all_oa_ref_ids: list[str] = []

        total = len(studies)
        # Step 1: Fetch OpenAlex metadata + referenced_works IDs
        if use_apis:
            for idx, st in enumerate(studies, 1):
                if progress_cb:
                    progress_cb(idx, total, f"OpenAlex: {st['study_id']} ({st.get('doi') or st.get('title','')[:35]})")
                w = self._fetch_openalex_work(st)
                if w:
                    oa_work_map[st["study_id"]] = w
                    all_oa_ref_ids.extend(w.get("referenced_works") or [])
                    # Backfill missing seed metadata if any
                    if not st.get("title") and w.get("title"):
                        st["title"] = w["title"]
                    if not st.get("year") and w.get("publication_year"):
                        st["year"] = str(w["publication_year"])
                    if not st.get("journal"):
                        loc = w.get("primary_location") or {}
                        src = (loc.get("source") or {}).get("display_name") or ""
                        st["journal"] = norm_journal_name(src)

            oa_resolved = self._resolve_openalex_refs(list(dict.fromkeys(all_oa_ref_ids)))
        else:
            oa_resolved = {}

        # Step 2: Assemble references per study with Crossref, Semantic Scholar, and PDF fallbacks
        for idx, st in enumerate(studies, 1):
            sid = st["study_id"]
            doi = norm_doi(st.get("doi", ""))
            refs_for_study: list[dict[str, Any]] = []
            sources_used: list[str] = []

            w = oa_work_map.get(sid)
            if w and (w.get("referenced_works") or []):
                sources_used.append("OpenAlex")
                for raw_oa_id in w["referenced_works"]:
                    oa_sid = short_openalex_id(raw_oa_id)
                    meta = oa_resolved.get(oa_sid, {})
                    r_doi = meta.get("ref_doi", "")
                    r_title = meta.get("ref_title", "") or f"OpenAlex Work {oa_sid}"
                    r_year = meta.get("ref_year", "")
                    refs_for_study.append(
                        {
                            "ref_id": canonical_ref_id(doi=r_doi, oa_id=oa_sid, title=r_title, year=r_year),
                            "ref_title": r_title,
                            "ref_year": r_year,
                            "ref_journal": meta.get("ref_journal", ""),
                            "ref_authors": meta.get("ref_authors", ""),
                            "ref_doi": r_doi,
                            "ref_openalex_id": oa_sid,
                            "ref_source": "OpenAlex",
                            "ref_cited_by_count": meta.get("ref_cited_by_count", 0),
                            "raw_citation": "",
                        }
                    )

            # Fallback 2: Crossref if OpenAlex had no references
            if not refs_for_study and use_apis and doi:
                if progress_cb:
                    progress_cb(idx, total, f"Crossref fallback: {sid} ({doi})")
                cr_refs = self._fetch_crossref_refs(doi)
                if cr_refs:
                    refs_for_study = cr_refs
                    sources_used.append("Crossref")

            # Fallback 3: Semantic Scholar
            if not refs_for_study and use_apis and doi:
                if progress_cb:
                    progress_cb(idx, total, f"Semantic Scholar fallback: {sid} ({doi})")
                s2_refs = self._fetch_s2_refs(doi)
                if s2_refs:
                    refs_for_study = s2_refs
                    sources_used.append("Semantic Scholar")

            # Fallback 4: Local PDF
            if not refs_for_study and use_pdf_fallback and self.pdf_dir:
                pdf_path = find_matching_pdf(st, self.pdf_dir)
                if pdf_path:
                    if progress_cb:
                        progress_cb(idx, total, f"PDF fallback: {sid} ({pdf_path.name})")
                    pdf_refs = extract_references_from_pdf(pdf_path)
                    if pdf_refs:
                        refs_for_study = pdf_refs
                        sources_used.append("PDF")

            # Deduplicate references within the same study
            seen_refs: set[str] = set()
            unique_refs: list[dict[str, Any]] = []
            for r in refs_for_study:
                rid = r["ref_id"]
                if rid not in seen_refs:
                    seen_refs.add(rid)
                    unique_refs.append(r)

            for r in unique_refs:
                long_rows.append(
                    {
                        "study_id": sid,
                        "study_title": st.get("title", ""),
                        "study_year": st.get("year", ""),
                        "study_journal": st.get("journal", ""),
                        "study_doi": doi,
                        **r,
                    }
                )

            st_copy = dict(st)
            st_copy["ref_count"] = len(unique_refs)
            st_copy["ref_extraction_source"] = "+".join(sources_used) if sources_used else "Tidak tersedia"
            updated_studies.append(st_copy)

        # Unify ref_ids across studies when one entry has a DOI and another only normalized title+year
        long_rows = unify_reference_ids(long_rows)
        return long_rows, updated_studies


def unify_reference_ids(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """
    Merge references that share normalized (title, year) or DOI across different sources
    so the same work cited via OpenAlex, Crossref, S2, or PDF gets one canonical ref_id.
    """
    title_year_to_doi_id: dict[tuple[str, str], dict[str, Any]] = {}
    for r in rows:
        nt = norm_text(r.get("ref_title"))
        yr = (r.get("ref_year") or "").strip()
        if r.get("ref_doi") and nt and not r["ref_title"].startswith("OpenAlex Work "):
            key = (nt[:90], yr)
            title_year_to_doi_id.setdefault(key, r)

    unified: list[dict[str, Any]] = []
    seen_pairs: set[tuple[str, str]] = set()
    for r in rows:
        row = dict(r)
        nt = norm_text(row.get("ref_title"))
        yr = (row.get("ref_year") or "").strip()
        if not row.get("ref_doi") and nt:
            match = title_year_to_doi_id.get((nt[:90], yr))
            if match:
                row["ref_id"] = match["ref_id"]
                row["ref_doi"] = match["ref_doi"]
                if not row.get("ref_journal") and match.get("ref_journal"):
                    row["ref_journal"] = match["ref_journal"]
                if not row.get("ref_authors") and match.get("ref_authors"):
                    row["ref_authors"] = match["ref_authors"]
                if not row.get("ref_openalex_id") and match.get("ref_openalex_id"):
                    row["ref_openalex_id"] = match["ref_openalex_id"]
        pair = (row["study_id"], row["ref_id"])
        if pair not in seen_pairs:
            seen_pairs.add(pair)
            unified.append(row)
    return unified


REF_FIELDS = [
    "study_id",
    "study_title",
    "study_year",
    "study_journal",
    "study_doi",
    "ref_id",
    "ref_title",
    "ref_year",
    "ref_journal",
    "ref_authors",
    "ref_doi",
    "ref_openalex_id",
    "ref_source",
    "ref_cited_by_count",
    "raw_citation",
]

STUDY_FIELDS = [
    "study_id",
    "title",
    "doi",
    "year",
    "journal",
    "authors",
    "abstract",
    "keywords",
    "source",
    "ref_count",
    "ref_extraction_source",
]


def save_extraction_outputs(
    out_dir: Path,
    long_rows: list[dict[str, Any]],
    studies: list[dict[str, Any]],
) -> tuple[Path, Path]:
    out_dir.mkdir(parents=True, exist_ok=True)
    ref_path = out_dir / "studi_referensi.csv"
    with ref_path.open("w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=REF_FIELDS, extrasaction="ignore")
        w.writeheader()
        w.writerows(long_rows)

    studies_path = out_dir / "corpus_studies.csv"
    with studies_path.open("w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=STUDY_FIELDS, extrasaction="ignore")
        w.writeheader()
        w.writerows(studies)
    return ref_path, studies_path


def load_extraction_outputs(data_dir: Path) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    ref_path = data_dir / "studi_referensi.csv"
    studies_path = data_dir / "corpus_studies.csv"
    rows: list[dict[str, Any]] = []
    studies: list[dict[str, Any]] = []
    if ref_path.exists():
        with ref_path.open("r", encoding="utf-8-sig", newline="") as f:
            rows = list(csv.DictReader(f))
    if studies_path.exists():
        with studies_path.open("r", encoding="utf-8-sig", newline="") as f:
            studies = list(csv.DictReader(f))
    return rows, studies
