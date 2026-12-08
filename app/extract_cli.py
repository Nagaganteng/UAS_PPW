"""
extract_cli.py — CLI untuk mengekstrak referensi dari hasil_gabungan.csv dan
mencetak ringkasan analisis ko-sitasi tertinggi (jurnal & referensi).

Pemakaian:
  python -m app.extract_cli --input data/hasil_gabungan.csv --out data
"""

from __future__ import annotations

import argparse
from pathlib import Path

from app.extractor import (
    ReferenceExtractor,
    parse_csv_studies,
    save_extraction_outputs,
)
from app.graph_analyzer import build_analysis


def main() -> None:
    parser = argparse.ArgumentParser(description="Ekstraksi referensi dan analisis ko-sitasi SLR.")
    parser.add_argument("--input", default="data/hasil_gabungan.csv", help="Path CSV studi SLR")
    parser.add_argument("--out", default="data", help="Folder output untuk studi_referensi.csv")
    parser.add_argument("--pdf-dir", default="data/pdf", help="Folder PDF fallback")
    parser.add_argument("--email", default="", help="Email untuk OpenAlex polite pool")
    parser.add_argument("--no-api", action="store_true", help="Hanya pakai cache/PDF lokal")
    args = parser.parse_args()

    out_dir = Path(args.out)
    studies = parse_csv_studies(Path(args.input))
    print(f"Memuat {len(studies)} studi dari {args.input}")

    extractor = ReferenceExtractor(
        cache_dir=out_dir / "cache",
        pdf_dir=Path(args.pdf_dir),
        email=args.email,
    )
    long_rows, updated_studies = extractor.extract_for_corpus(
        studies,
        use_apis=not args.no_api,
        use_pdf_fallback=True,
        progress_cb=lambda i, n, msg: print(f"[{i}/{n}] {msg}", flush=True),
    )
    ref_path, study_path = save_extraction_outputs(out_dir, long_rows, updated_studies)
    print(f"\nTersimpan: {ref_path} ({len(long_rows)} baris studi-referensi)")
    print(f"Tersimpan: {study_path} ({len(updated_studies)} studi)")

    analysis = build_analysis(long_rows, updated_studies, mode="cocitation_journal", min_citations=1, min_cocitation=1)
    print("\n=== TOP 10 JURNAL KO-SITASI TERTINGGI ===")
    for rank, j in enumerate(analysis["rankings"]["top_cocited_journals"][:10], 1):
        print(
            f"{rank:2d}. {j['journal']} | weighted_degree={j['cocitation_weighted_degree']} "
            f"| kutipan_korpus={j['corpus_citations']} | studi={j['citing_studies']}"
        )

    print("\n=== TOP 10 REFERENSI KO-SITASI TERTINGGI ===")
    for rank, r in enumerate(analysis["rankings"]["top_cocited_references"][:10], 1):
        print(
            f"{rank:2d}. ({r['year']}) {r['title'][:75]} [{r['journal']}] "
            f"| weighted_degree={r['cocitation_weighted_degree']} | kutipan={r['corpus_citations']}"
        )


if __name__ == "__main__":
    main()
