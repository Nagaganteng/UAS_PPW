from pathlib import Path

from app.extractor import (
    extract_references_from_pdf,
    norm_doi,
    norm_journal_name,
    parse_bibtex_text,
    parse_csv_studies,
    parse_doi_list_text,
    parse_ris_text,
    unify_reference_ids,
)
from app.graph_analyzer import build_analysis, export_graphml
from app.main import app, export_graphml_endpoint, get_graph, get_studies, health, index


def test_normalizers_and_parsers():
    assert norm_doi("https://doi.org/10.3390/RS11212492.") == "10.3390/rs11212492"
    assert norm_journal_name("remote sensing.") == "Remote Sensing"
    assert norm_journal_name("IEEE transactions on geoscience and remote sensing") == (
        "IEEE Transactions on Geoscience and Remote Sensing"
    )

    ris = "TY  - JOUR\nTI  - Test Paper\nAU  - Doe, J.\nPY  - 2023\nT2  - Remote Sensing\nDO  - 10.1234/abc\nER  - \n"
    assert len(parse_ris_text(ris)) == 1

    bib = '@article{k1, title={Deep Cloud Removal}, author={Ali and Budi}, year={2024}, journal={ISPRS}, doi={10.5555/test}}'
    parsed_bib = parse_bibtex_text(bib)
    assert len(parsed_bib) == 1
    assert parsed_bib[0]["doi"] == "10.5555/test"

    dois = parse_doi_list_text("10.1371/journal.pone.0272300\nhttps://doi.org/10.1007/s42452-023-05280-4")
    assert len(dois) == 2


def test_pdf_extraction_on_real_sample():
    pdf_path = Path("data/pdf/00003_10.1371journal.pone.0272300.pdf")
    assert pdf_path.exists()
    refs = extract_references_from_pdf(pdf_path)
    assert len(refs) >= 30
    assert any(r["ref_doi"] == "10.3390/rs6020964" for r in refs)


def test_unify_and_cocitation_analysis():
    studies = [
        {"study_id": "S001", "title": "Paper X", "year": "2023", "journal": "J1", "doi": "10.1/x"},
        {"study_id": "S002", "title": "Paper Y", "year": "2024", "journal": "J2", "doi": "10.1/y"},
        {"study_id": "S003", "title": "Paper Z", "year": "2025", "journal": "J3", "doi": "10.1/z"},
    ]
    rows = [
        # X cites A, B, C
        {"study_id": "S001", "ref_id": "doi:10.1/a", "ref_title": "Alpha Study", "ref_year": "2018", "ref_journal": "Remote Sensing", "ref_doi": "10.1/a"},
        {"study_id": "S001", "ref_id": "doi:10.1/b", "ref_title": "Beta Study", "ref_year": "2019", "ref_journal": "ISPRS Journal", "ref_doi": "10.1/b"},
        {"study_id": "S001", "ref_id": "doi:10.1/c", "ref_title": "Gamma Study", "ref_year": "2020", "ref_journal": "Plos One", "ref_doi": "10.1/c"},
        # Y cites A, B (A has no DOI in Y, test unification!)
        {"study_id": "S002", "ref_id": "norm:alphastudy_2018", "ref_title": "Alpha Study", "ref_year": "2018", "ref_journal": "", "ref_doi": ""},
        {"study_id": "S002", "ref_id": "doi:10.1/b", "ref_title": "Beta Study", "ref_year": "2019", "ref_journal": "ISPRS Journal", "ref_doi": "10.1/b"},
        # Z cites A, B, D
        {"study_id": "S003", "ref_id": "doi:10.1/a", "ref_title": "Alpha Study", "ref_year": "2018", "ref_journal": "Remote Sensing", "ref_doi": "10.1/a"},
        {"study_id": "S003", "ref_id": "doi:10.1/b", "ref_title": "Beta Study", "ref_year": "2019", "ref_journal": "ISPRS Journal", "ref_doi": "10.1/b"},
        {"study_id": "S003", "ref_id": "doi:10.1/d", "ref_title": "Delta Study", "ref_year": "2021", "ref_journal": "IEEE TGRS", "ref_doi": "10.1/d"},
    ]
    unified = unify_reference_ids(rows)
    assert all(r["ref_id"] == "doi:10.1/a" for r in unified if r["ref_title"] == "Alpha Study")

    # Reference co-citation (matches Slide 6 example: A-B weight 3!)
    res_ref = build_analysis(unified, studies, mode="cocitation_ref", min_citations=1, min_cocitation=1)
    ab_edge = [e for e in res_ref["edges"] if {e["source"], e["target"]} == {"doi:10.1/a", "doi:10.1/b"}]
    assert len(ab_edge) == 1
    assert ab_edge[0]["weight"] == 3

    # Journal co-citation
    res_j = build_analysis(unified, studies, mode="cocitation_journal", min_citations=1, min_cocitation=1)
    top_j_names = [j["journal"] for j in res_j["rankings"]["top_cocited_journals"][:2]]
    assert set(top_j_names) == {"Remote Sensing", "ISPRS Journal"}

    # Coupling paper-paper
    res_c = build_analysis(unified, studies, mode="coupling", min_coupling=2)
    assert res_c["stats"]["edge_count"] == 3

    # GraphML export
    xml = export_graphml(res_ref)
    assert "<graphml" in xml and "Alpha Study" in xml


def test_fastapi_endpoints():
    csv_studies = parse_csv_studies("data/hasil_gabungan.csv")
    assert len(csv_studies) == 34

    route_paths = {r.path for r in app.routes}
    assert {"/", "/api/health", "/api/graph", "/api/extract", "/api/upload"}.issubset(route_paths)

    r_home = index()
    assert r_home.status_code == 200
    assert "SLR Citation Graph" in r_home.body.decode("utf-8")

    r_health = health()
    assert r_health["studies"] >= 1

    r_studies = get_studies()
    assert r_studies["total"] >= 1

    r_graph = get_graph(
        mode="cocitation_journal",
        min_citations=1,
        min_cocitation=1,
        min_coupling=2,
        max_nodes=150,
        keyword="",
    )
    assert "rankings" in r_graph

    r_gml = export_graphml_endpoint(
        mode="cocitation_journal",
        min_citations=1,
        min_cocitation=1,
        min_coupling=2,
        max_nodes=150,
        keyword="",
    )
    assert "<graphml" in r_gml.body.decode("utf-8")
