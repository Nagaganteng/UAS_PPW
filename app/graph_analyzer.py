"""
graph_analyzer.py — Pembangunan graf bibliometrik & analisis ko-sitasi berbasis NetworkX.

Mendukung 4 mode graf sesuai materi SLR:
1. cocitation_ref     : Graf Ko-sitasi Referensi (Paper R1 -- R2 dikutip bersama)
2. cocitation_journal : Graf Ko-sitasi Jurnal/Venue (J1 -- J2 dikutip bersama)
3. coupling           : Graf Kopling Bibliografis (Paper P1 -- P2 berbagi referensi)
4. direct             : Graf Sitasi Langsung (Paper -> Referensi / Paper -> Paper)

Menghitung metrik jaringan (Degree, Weighted Degree, Betweenness Centrality,
Density, Modularity) dan deteksi klaster Louvain.
"""

from __future__ import annotations

import io
import itertools
import re
from collections import Counter, defaultdict
from typing import Any

import networkx as nx

from app.extractor import norm_doi, norm_journal_name, norm_text


def _matches_keyword_expr(text: str, expr: str) -> bool:
    """
    Filter boolean mirip citationgraph.org:
    - Koma (,) berarti OR antar klausa
    - && berarti AND di dalam klausa
    """
    if not expr or not expr.strip():
        return True
    haystack = text.lower()
    or_clauses = [c.strip() for c in expr.split(",") if c.strip()]
    if not or_clauses:
        return True
    for clause in or_clauses:
        and_terms = [t.strip().lower() for t in clause.split("&&") if t.strip()]
        if and_terms and all(term in haystack for term in and_terms):
            return True
    return False


def _compute_clusters_and_metrics(G: nx.Graph, max_nodes: int = 180) -> tuple[nx.Graph, dict[str, Any]]:
    """Trim to top nodes if too large, compute Louvain clusters, modularity, density, and centralities."""
    if G.number_of_nodes() > max_nodes:
        # Keep nodes with highest weighted_degree + citation_count
        ranked = sorted(
            G.nodes(data=True),
            key=lambda x: (
                x[1].get("is_seed", False),
                sum(d.get("weight", 1) for _, _, d in G.edges(x[0], data=True)),
                x[1].get("citation_count", 0),
            ),
            reverse=True,
        )
        keep = {nid for nid, _ in ranked[:max_nodes]}
        G = G.subgraph(keep).copy()

    G_undir = G.to_undirected() if G.is_directed() else G

    # Community detection (Louvain)
    node_cluster: dict[str, int] = {}
    modularity = 0.0
    communities: list[set[str]] = []
    if G_undir.number_of_nodes() > 0:
        if G_undir.number_of_edges() > 0:
            communities = nx.community.louvain_communities(G_undir, weight="weight", seed=42)
            # Sort communities largest first so Cluster 1 is the biggest cluster
            communities = sorted(communities, key=len, reverse=True)
            modularity = float(nx.community.modularity(G_undir, communities, weight="weight"))
        else:
            communities = [{n} for n in G_undir.nodes()]

        for cid, comm in enumerate(communities, 1):
            for n in comm:
                node_cluster[n] = cid

    # Centralities
    betweenness = (
        nx.betweenness_centrality(G_undir, normalized=True)
        if G_undir.number_of_nodes() > 2 and G_undir.number_of_edges() > 0
        else {n: 0.0 for n in G_undir.nodes()}
    )

    density = float(nx.density(G_undir)) if G_undir.number_of_nodes() > 1 else 0.0

    for nid in G.nodes():
        w_deg = sum(float(d.get("weight", 1)) for _, _, d in G_undir.edges(nid, data=True))
        G.nodes[nid]["degree"] = int(G_undir.degree(nid))
        G.nodes[nid]["weighted_degree"] = round(w_deg, 2)
        G.nodes[nid]["betweenness"] = round(float(betweenness.get(nid, 0.0)), 4)
        G.nodes[nid]["cluster"] = int(node_cluster.get(nid, 1))

    stats = {
        "node_count": G.number_of_nodes(),
        "edge_count": G.number_of_edges(),
        "density": round(density, 4),
        "modularity": round(modularity, 4),
        "cluster_count": len([c for c in communities if len(c) > 0]),
    }
    return G, stats


def _cluster_summaries(G: nx.Graph) -> list[dict[str, Any]]:
    by_cluster: dict[int, list[dict[str, Any]]] = defaultdict(list)
    for nid, data in G.nodes(data=True):
        by_cluster[data.get("cluster", 1)].append({"id": nid, **data})

    stop = {
        "using", "based", "from", "with", "for", "and", "the", "study", "analysis",
        "method", "methods", "approach", "data", "model", "models", "classification",
        "remote", "sensing", "images", "imagery", "mapping", "land", "cover",
    }
    summaries: list[dict[str, Any]] = []
    for cid in sorted(by_cluster):
        members = sorted(
            by_cluster[cid],
            key=lambda m: (m.get("weighted_degree", 0), m.get("citation_count", 0)),
            reverse=True,
        )
        words: Counter[str] = Counter()
        for m in members[:20]:
            for tok in re.findall(r"[a-zA-Z][a-zA-Z0-9\-]{2,}", m.get("label", "").lower()):
                if tok not in stop:
                    words[tok] += 1
        top_terms = [w for w, _ in words.most_common(4)]
        summaries.append(
            {
                "cluster": cid,
                "size": len(members),
                "suggested_label": ", ".join(top_terms) if top_terms else f"Klaster {cid}",
                "top_members": [
                    {
                        "id": m["id"],
                        "label": m.get("label", ""),
                        "year": m.get("year", ""),
                        "journal": m.get("journal", ""),
                        "weighted_degree": m.get("weighted_degree", 0),
                        "citation_count": m.get("citation_count", 0),
                    }
                    for m in members[:5]
                ],
            }
        )
    return summaries


def build_analysis(
    ref_rows: list[dict[str, Any]],
    studies: list[dict[str, Any]],
    mode: str = "cocitation_ref",
    min_citations: int = 2,
    min_cocitation: int = 2,
    min_coupling: int = 2,
    max_nodes: int = 150,
    keyword_filter: str = "",
) -> dict[str, Any]:
    """
    Build the requested bibliometric graph and compute all co-citation & coupling rankings.
    """
    study_map: dict[str, dict[str, Any]] = {s["study_id"]: s for s in studies}

    # Index corpus papers by DOI and normalized title+year so intra-corpus citations link cleanly
    seed_by_doi: dict[str, str] = {}
    seed_by_title_yr: dict[tuple[str, str], str] = {}
    for s in studies:
        d = norm_doi(s.get("doi", ""))
        if d:
            seed_by_doi[d] = s["study_id"]
        nt = norm_text(s.get("title", ""))
        if nt:
            seed_by_title_yr[(nt[:90], (s.get("year") or "")[:4])] = s["study_id"]

    # Collect per-reference metadata & citing studies
    ref_meta: dict[str, dict[str, Any]] = {}
    ref_citing_studies: dict[str, set[str]] = defaultdict(set)
    study_to_refs: dict[str, set[str]] = defaultdict(set)

    # Journal-level aggregations
    journal_citing_studies: dict[str, set[str]] = defaultdict(set)
    journal_ref_hits: Counter[str] = Counter()
    journal_unique_refs: dict[str, set[str]] = defaultdict(set)
    study_to_journals: dict[str, Counter[str]] = defaultdict(Counter)

    for row in ref_rows:
        sid = row.get("study_id", "")
        rid = row.get("ref_id", "")
        if not sid or not rid:
            continue
        if sid not in study_map:
            study_map[sid] = {
                "study_id": sid,
                "title": row.get("study_title", sid),
                "year": row.get("study_year", ""),
                "journal": row.get("study_journal", ""),
                "doi": row.get("study_doi", ""),
                "authors": "",
            }

        study_to_refs[sid].add(rid)
        ref_citing_studies[rid].add(sid)

        r_journal = norm_journal_name(row.get("ref_journal", ""))
        if r_journal:
            journal_citing_studies[r_journal].add(sid)
            journal_ref_hits[r_journal] += 1
            journal_unique_refs[r_journal].add(rid)
            study_to_journals[sid][r_journal] += 1

        if rid not in ref_meta:
            ref_meta[rid] = {
                "ref_id": rid,
                "title": row.get("ref_title", "") or rid,
                "year": (row.get("ref_year") or "")[:4],
                "journal": r_journal,
                "authors": row.get("ref_authors", ""),
                "doi": norm_doi(row.get("ref_doi", "")),
                "openalex_id": row.get("ref_openalex_id", ""),
                "global_citations": int(row.get("ref_cited_by_count") or 0),
                "source": row.get("ref_source", ""),
            }
        else:
            # Enrich missing metadata fields
            m = ref_meta[rid]
            if (not m["title"] or m["title"].startswith("OpenAlex Work ")) and row.get("ref_title"):
                m["title"] = row["ref_title"]
            if not m["journal"] and r_journal:
                m["journal"] = r_journal
            if not m["year"] and row.get("ref_year"):
                m["year"] = (row.get("ref_year") or "")[:4]
            if not m["doi"] and row.get("ref_doi"):
                m["doi"] = norm_doi(row.get("ref_doi"))
            if not m["authors"] and row.get("ref_authors"):
                m["authors"] = row["ref_authors"]

    # -----------------------------------------------------------------------
    # 1) Global Reference Co-citation Pairs & Rankings
    # -----------------------------------------------------------------------
    ref_pair_studies: dict[tuple[str, str], list[str]] = defaultdict(list)
    for sid, rids in study_to_refs.items():
        sorted_rids = sorted(rids)
        for a, b in itertools.combinations(sorted_rids, 2):
            ref_pair_studies[(a, b)].append(sid)

    # -----------------------------------------------------------------------
    # 2) Global Journal Co-citation Pairs & Rankings
    # -----------------------------------------------------------------------
    journal_pair_studies: dict[tuple[str, str], list[str]] = defaultdict(list)
    journal_pair_intensity: Counter[tuple[str, str]] = Counter()
    for sid, j_counts in study_to_journals.items():
        j_names = sorted(j_counts.keys())
        for ja, jb in itertools.combinations(j_names, 2):
            journal_pair_studies[(ja, jb)].append(sid)
            journal_pair_intensity[(ja, jb)] += min(j_counts[ja], j_counts[jb])

    # -----------------------------------------------------------------------
    # 3) Global Bibliographic Coupling (Paper-Paper)
    # -----------------------------------------------------------------------
    coupling_pairs: dict[tuple[str, str], list[str]] = {}
    sids_with_refs = sorted(study_to_refs.keys())
    for sa, sb in itertools.combinations(sids_with_refs, 2):
        shared = sorted(study_to_refs[sa] & study_to_refs[sb])
        if shared:
            coupling_pairs[(sa, sb)] = shared

    # Build the requested graph mode
    if mode == "cocitation_journal":
        G = nx.Graph()
        eligible_journals = {
            j for j, hits in journal_ref_hits.items()
            if hits >= min_citations and _matches_keyword_expr(j, keyword_filter)
        }
        for j in eligible_journals:
            G.add_node(
                j,
                label=j,
                title=j,
                year="",
                journal=j,
                authors="",
                doi="",
                is_seed=False,
                node_type="journal",
                citation_count=int(journal_ref_hits[j]),
                citing_study_count=len(journal_citing_studies[j]),
                unique_ref_count=len(journal_unique_refs[j]),
            )
        for (ja, jb), sids in journal_pair_studies.items():
            if ja in eligible_journals and jb in eligible_journals and len(sids) >= min_cocitation:
                G.add_edge(
                    ja,
                    jb,
                    weight=len(sids),
                    intensity=int(journal_pair_intensity[(ja, jb)]),
                    citing_studies=sids[:20],
                )
        # Drop isolated nodes only when min_cocitation > 1
        if min_cocitation > 1:
            G.remove_nodes_from(list(nx.isolates(G)))

    elif mode == "coupling":
        G = nx.Graph()
        for sid, st in study_map.items():
            blob = " ".join([
                st.get("title", ""), st.get("journal", ""), st.get("authors", ""),
                st.get("keywords", ""), st.get("abstract", ""), str(st.get("year", "")),
            ])
            if not _matches_keyword_expr(blob, keyword_filter):
                continue
            G.add_node(
                sid,
                label=st.get("title") or sid,
                title=st.get("title") or sid,
                year=(st.get("year") or "")[:4],
                journal=st.get("journal", ""),
                authors=st.get("authors", ""),
                doi=norm_doi(st.get("doi", "")),
                is_seed=True,
                node_type="seed_paper",
                citation_count=len(study_to_refs.get(sid, set())),
                citing_study_count=1,
            )
        for (sa, sb), shared in coupling_pairs.items():
            if sa in G and sb in G and len(shared) >= min_coupling:
                G.add_edge(
                    sa,
                    sb,
                    weight=len(shared),
                    shared_refs=[ref_meta.get(r, {}).get("title", r) for r in shared[:15]],
                )

    elif mode == "direct":
        G = nx.DiGraph()
        # Add seed papers
        for sid, st in study_map.items():
            blob = " ".join([
                st.get("title", ""), st.get("journal", ""), st.get("authors", ""),
                st.get("keywords", ""), str(st.get("year", "")),
            ])
            if keyword_filter and not _matches_keyword_expr(blob, keyword_filter):
                continue
            G.add_node(
                sid,
                label=st.get("title") or sid,
                title=st.get("title") or sid,
                year=(st.get("year") or "")[:4],
                journal=st.get("journal", ""),
                authors=st.get("authors", ""),
                doi=norm_doi(st.get("doi", "")),
                is_seed=True,
                node_type="seed_paper",
                citation_count=len(study_to_refs.get(sid, set())),
                citing_study_count=0,
            )

        # Add cited references meeting min_citations (plus intra-corpus paper->paper links)
        for rid, meta in ref_meta.items():
            # Check if this reference is actually one of our corpus seed papers
            linked_seed = None
            if meta["doi"] and meta["doi"] in seed_by_doi:
                linked_seed = seed_by_doi[meta["doi"]]
            elif meta["title"]:
                nt = norm_text(meta["title"])[:90]
                linked_seed = seed_by_title_yr.get((nt, meta["year"]))

            if linked_seed and linked_seed in G:
                for sid in ref_citing_studies[rid]:
                    if sid in G and sid != linked_seed:
                        G.add_edge(sid, linked_seed, weight=1, edge_type="paper_to_paper")
                continue

            c_count = len(ref_citing_studies[rid])
            if c_count < min_citations:
                continue
            blob = " ".join([meta["title"], meta["journal"], meta["authors"], meta["year"], meta["doi"]])
            if not _matches_keyword_expr(blob, keyword_filter):
                continue
            G.add_node(
                rid,
                label=meta["title"],
                title=meta["title"],
                year=meta["year"],
                journal=meta["journal"],
                authors=meta["authors"],
                doi=meta["doi"],
                is_seed=False,
                node_type="reference",
                citation_count=c_count,
                global_citations=meta["global_citations"],
            )
            for sid in ref_citing_studies[rid]:
                if sid in G:
                    G.add_edge(sid, rid, weight=1, edge_type="direct_citation")

    else:  # default: "cocitation_ref"
        G = nx.Graph()
        eligible_refs = set()
        for rid, meta in ref_meta.items():
            c_count = len(ref_citing_studies[rid])
            if c_count < min_citations:
                continue
            blob = " ".join([meta["title"], meta["journal"], meta["authors"], meta["year"], meta["doi"]])
            if not _matches_keyword_expr(blob, keyword_filter):
                continue
            eligible_refs.add(rid)
            G.add_node(
                rid,
                label=meta["title"],
                title=meta["title"],
                year=meta["year"],
                journal=meta["journal"],
                authors=meta["authors"],
                doi=meta["doi"],
                is_seed=False,
                node_type="reference",
                citation_count=c_count,
                global_citations=meta["global_citations"],
            )
        for (ra, rb), sids in ref_pair_studies.items():
            if ra in eligible_refs and rb in eligible_refs and len(sids) >= min_cocitation:
                G.add_edge(
                    ra,
                    rb,
                    weight=len(sids),
                    citing_studies=sids[:20],
                )
        if min_cocitation > 1:
            G.remove_nodes_from(list(nx.isolates(G)))

    G, stats = _compute_clusters_and_metrics(G, max_nodes=max_nodes)
    clusters = _cluster_summaries(G)

    # Serialize nodes & edges for frontend
    nodes_out = []
    for nid, data in G.nodes(data=True):
        nodes_out.append({"id": nid, **data})

    edges_out = []
    for u, v, data in G.edges(data=True):
        edges_out.append({"source": u, "target": v, **data})

    # -----------------------------------------------------------------------
    # Build Full Co-Citation Rankings (always computed at w>=1 & w>=min_cocitation)
    # -----------------------------------------------------------------------
    # A) Journal Co-citation Ranking (Answers: "mana jurnal yang ko-sitasinya paling tinggi")
    j_graph = nx.Graph()
    for j, hits in journal_ref_hits.items():
        j_graph.add_node(j, citation_count=hits, citing_studies=len(journal_citing_studies[j]))
    for (ja, jb), sids in journal_pair_studies.items():
        if len(sids) >= 1:
            j_graph.add_edge(ja, jb, weight=len(sids), intensity=int(journal_pair_intensity[(ja, jb)]))
    j_betw = (
        nx.betweenness_centrality(j_graph, normalized=True)
        if j_graph.number_of_nodes() > 2 and j_graph.number_of_edges() > 0
        else {}
    )
    j_comms = (
        sorted(nx.community.louvain_communities(j_graph, weight="weight", seed=42), key=len, reverse=True)
        if j_graph.number_of_edges() > 0
        else []
    )
    j_cluster_map = {n: cid for cid, c in enumerate(j_comms, 1) for n in c}

    top_cocited_journals = []
    for j in j_graph.nodes():
        w_deg = sum(d["weight"] for _, _, d in j_graph.edges(j, data=True))
        intensity_sum = sum(d["intensity"] for _, _, d in j_graph.edges(j, data=True))
        top_cocited_journals.append(
            {
                "journal": j,
                "cocitation_weighted_degree": int(w_deg),
                "cocitation_pair_intensity": int(intensity_sum),
                "cocitation_partners": int(j_graph.degree(j)),
                "corpus_citations": int(journal_ref_hits[j]),
                "citing_studies": len(journal_citing_studies[j]),
                "unique_refs": len(journal_unique_refs[j]),
                "betweenness": round(float(j_betw.get(j, 0.0)), 4),
                "cluster": int(j_cluster_map.get(j, 1)),
            }
        )
    top_cocited_journals.sort(
        key=lambda x: (x["cocitation_weighted_degree"], x["corpus_citations"], x["cocitation_partners"]),
        reverse=True,
    )

    top_journal_pairs = sorted(
        [
            {
                "journal_a": ja,
                "journal_b": jb,
                "cocitation_weight": len(sids),
                "pair_intensity": int(journal_pair_intensity[(ja, jb)]),
                "citing_studies": [study_map[s].get("title", s)[:60] for s in sids[:6]],
            }
            for (ja, jb), sids in journal_pair_studies.items()
            if len(sids) >= 1
        ],
        key=lambda x: (x["cocitation_weight"], x["pair_intensity"]),
        reverse=True,
    )[:50]

    # B) Reference / Paper Co-citation Ranking
    r_graph = nx.Graph()
    for rid, sids in ref_citing_studies.items():
        if len(sids) >= max(1, min(min_citations, 2)):
            r_graph.add_node(rid, citation_count=len(sids))
    for (ra, rb), sids in ref_pair_studies.items():
        if ra in r_graph and rb in r_graph and len(sids) >= 1:
            r_graph.add_edge(ra, rb, weight=len(sids))
    r_betw = (
        nx.betweenness_centrality(r_graph, normalized=True)
        if 2 < r_graph.number_of_nodes() <= 500 and r_graph.number_of_edges() > 0
        else {}
    )
    top_cocited_references = []
    for rid in r_graph.nodes():
        meta = ref_meta[rid]
        w_deg = sum(d["weight"] for _, _, d in r_graph.edges(rid, data=True))
        top_cocited_references.append(
            {
                "ref_id": rid,
                "title": meta["title"],
                "year": meta["year"],
                "journal": meta["journal"],
                "authors": meta["authors"],
                "doi": meta["doi"],
                "cocitation_weighted_degree": int(w_deg),
                "cocitation_partners": int(r_graph.degree(rid)),
                "corpus_citations": len(ref_citing_studies[rid]),
                "global_citations": meta["global_citations"],
                "betweenness": round(float(r_betw.get(rid, 0.0)), 4),
            }
        )
    top_cocited_references.sort(
        key=lambda x: (x["cocitation_weighted_degree"], x["corpus_citations"]),
        reverse=True,
    )

    top_reference_pairs = sorted(
        [
            {
                "ref_a_id": ra,
                "ref_a_title": ref_meta[ra]["title"],
                "ref_a_journal": ref_meta[ra]["journal"],
                "ref_a_year": ref_meta[ra]["year"],
                "ref_b_id": rb,
                "ref_b_title": ref_meta[rb]["title"],
                "ref_b_journal": ref_meta[rb]["journal"],
                "ref_b_year": ref_meta[rb]["year"],
                "cocitation_weight": len(sids),
                "citing_study_ids": sids,
            }
            for (ra, rb), sids in ref_pair_studies.items()
            if len(sids) >= 2
        ],
        key=lambda x: x["cocitation_weight"],
        reverse=True,
    )[:50]

    # C) Paper-Paper Coupling Ranking
    top_coupled_papers = sorted(
        [
            {
                "study_a_id": sa,
                "study_a_title": study_map[sa].get("title", sa),
                "study_a_year": study_map[sa].get("year", ""),
                "study_b_id": sb,
                "study_b_title": study_map[sb].get("title", sb),
                "study_b_year": study_map[sb].get("year", ""),
                "shared_references": len(shared),
                "sample_shared": [ref_meta.get(r, {}).get("title", r) for r in shared[:5]],
            }
            for (sa, sb), shared in coupling_pairs.items()
        ],
        key=lambda x: x["shared_references"],
        reverse=True,
    )[:50]

    # Corpus overview metrics
    studies_with_refs = sum(1 for s in studies if len(study_to_refs.get(s["study_id"], set())) > 0)
    overview = {
        "total_studies": len(study_map),
        "studies_with_references": studies_with_refs,
        "total_ref_links": len(ref_rows),
        "unique_references": len(ref_meta),
        "unique_ref_journals": len(journal_ref_hits),
        "top_journal": top_cocited_journals[0] if top_cocited_journals else None,
        "top_reference": top_cocited_references[0] if top_cocited_references else None,
    }

    return {
        "mode": mode,
        "directed": G.is_directed(),
        "stats": stats,
        "overview": overview,
        "nodes": nodes_out,
        "edges": edges_out,
        "clusters": clusters,
        "rankings": {
            "top_cocited_journals": top_cocited_journals[:60],
            "top_journal_pairs": top_journal_pairs,
            "top_cocited_references": top_cocited_references[:60],
            "top_reference_pairs": top_reference_pairs,
            "top_coupled_papers": top_coupled_papers,
        },
    }


def export_graphml(analysis_result: dict[str, Any]) -> str:
    """Export current graph from build_analysis() as GraphML XML string (for Gephi / Cytoscape)."""
    G = nx.DiGraph() if analysis_result.get("directed") else nx.Graph()
    for n in analysis_result.get("nodes", []):
        attrs = {
            k: (str(v) if isinstance(v, (list, dict)) else v)
            for k, v in n.items()
            if k != "id" and v is not None
        }
        G.add_node(n["id"], **attrs)
    for e in analysis_result.get("edges", []):
        attrs = {
            k: (", ".join(map(str, v)) if isinstance(v, list) else str(v) if isinstance(v, dict) else v)
            for k, v in e.items()
            if k not in ("source", "target") and v is not None
        }
        G.add_edge(e["source"], e["target"], **attrs)
    buf = io.BytesIO()
    nx.write_graphml(G, buf)
    return buf.getvalue().decode("utf-8")
