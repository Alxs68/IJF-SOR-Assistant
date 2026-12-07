"""M9b - Canal de recuperacion Padre-Hijo en el RRE (offline: sin LLM ni red)."""
import json
import os
import sys

import numpy as np
import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
for _p in (ROOT, os.path.join(ROOT, "src"), os.path.join(ROOT, "scripts"), os.path.join(ROOT, "tests")):
    if _p not in sys.path:
        sys.path.insert(0, _p)
import build_parent_child_index as bpc  # noqa: E402
from src import parent_child_retriever as pcr  # noqa: E402
from src import rre_engine as R  # noqa: E402
from test_parent_child_index import doc, ingest, ln, page, sample_pages  # noqa: E402


# ------------------------------------------------------------------------------------------------ capa sintetica

def _write_layer(tmp_path, with_dense=True, stale=False):
    primary_parents, primary_children, _ = ingest(sample_pages())
    guide_pages = [page(1, [ln("Osaekomi explained", 60, 20, True, "g1"),
                            ln("The referee shows osaekomi with the arm; see Article 17.", 100, block="g2")],
                        images=[(300, 200, 560, 400)], header=False)]
    g_parents, g_children, _, _ = bpc.ingest_document(doc("GUIDE", 2, "page", ()), ROOT, bpc.KeywordTagger(),
                                                   bpc.SanctionTagger(), [], pages=guide_pages)
    parents, children = primary_parents + g_parents, primary_children + g_children
    bpc.resolve_references(parents, children, "TEST_DOC")
    for name, rows in (("parents.jsonl", parents), ("children.jsonl", children)):
        with open(tmp_path / name, "w", encoding="utf-8") as fh:
            for r in rows:
                fh.write(json.dumps(r) + "\n")
    (tmp_path / "bm25_index.json").write_text(json.dumps(bpc.build_bm25(children)), encoding="utf-8")
    if with_dense:
        vocab = sorted({t for c in children for t in pcr.tokenize(c["text"])})
        m = np.array([[1.0 if t in set(pcr.tokenize(c["text"])) else 0.0 for t in vocab] for c in children],
                     dtype=np.float32)
        m /= np.linalg.norm(m, axis=1, keepdims=True)
        np.save(tmp_path / pcr.DENSE_MATRIX, m)
        texts = "\n".join(c["text_sha256"] for c in children)
        meta = {"doc_ids": [c["chunk_id"] for c in children],
                "children_texts_sha256": "0" * 64 if stale else bpc.sha256_text(texts)}
        (tmp_path / pcr.DENSE_META).write_text(json.dumps(meta), encoding="utf-8")
    return parents, children


def _passages(parents):
    """Pasajes SOR simulados: uno por pagina con el texto de sus padres; la pagina 2 lleva ademas un pasaje ajeno."""
    by_page = {}
    for p in parents:
        if p["authority_level"] == 1:
            for pg in p["pages"]:
                by_page.setdefault(pg, []).append(p["heading"] + "\n" + p["text"])
    out = {f"T-P{pg:03d}-S001": {"pdf_page_index": pg, "text_original": "\n".join(t)} for pg, t in by_page.items()}
    out["T-P002-S999"] = {"pdf_page_index": 2, "text_original": "Unrelated passage on the same page."}
    return out


def test_projection_maps_sor_parents_to_passages_by_page_and_heading(tmp_path):
    parents, _ = _write_layer(tmp_path)
    channel = pcr.ParentChildChannel(pcr.ParentChildIndex(str(tmp_path)), _passages(parents))
    art18 = next(p for p in parents if p["label"] == "18")
    assert channel.parent_passages[art18["chunk_id"]] == ["T-P002-S001"], "el pasaje sin el encabezado se descarta"
    assert all(p["doc_id"] == "TEST_DOC" for cid, p in channel.index.parents.items() if cid in channel.parent_passages)


def test_search_goes_child_to_parent_and_scores_sor_passages(tmp_path):
    parents, _ = _write_layer(tmp_path)
    channel = pcr.ParentChildChannel(pcr.ParentChildIndex(str(tmp_path)), _passages(parents))
    res = channel.search("judogi white blue")
    top = res["parents"][0]
    assert top["label"] == "C1.1" and top["passage_ids"] == ["T-P004-S001"]
    assert res["passage_scores"]["T-P004-S001"] == pytest.approx(1.0 / (pcr.PC_K_RRF + 1))
    assert any(r.startswith("HIJO:") for r in top["reasons"])


def test_cross_references_propagate_to_the_cited_parent(tmp_path):
    parents, _ = _write_layer(tmp_path)
    channel = pcr.ParentChildChannel(pcr.ParentChildIndex(str(tmp_path)), _passages(parents))
    res = channel.search("pull the opponent down penalised", ref_depth=1)
    art17 = next(p for p in res["parents"] if p["label"] == "17")
    assert any(r.startswith("REMISION_DESDE:") for r in art17["reasons"])
    no_refs = channel.search("pull the opponent down penalised", ref_depth=0)
    assert all(not any(r.startswith("REMISION") for r in p["reasons"]) for p in no_refs["parents"])
    expanded = dict(channel.referenced_passages("T-P002-S001"))
    assert "T-P001-S001" in expanded


def test_secondary_documents_travel_as_auxiliary_context_never_as_evidence(tmp_path):
    parents, _ = _write_layer(tmp_path)
    channel = pcr.ParentChildChannel(pcr.ParentChildIndex(str(tmp_path)), _passages(parents))
    res = channel.search("referee shows osaekomi with the arm")
    assert res["auxiliary"] and res["auxiliary"][0]["doc_id"] == "GUIDE"
    aux = res["auxiliary"][0]
    assert aux["authority_level"] == 2 and aux["has_diagram"] is True and "osaekomi" in aux["text"]
    assert all(pid.startswith("T-P") for pid in res["passage_scores"])


def test_stale_or_missing_dense_matrix_falls_back_to_bm25(tmp_path):
    _write_layer(tmp_path, stale=True)
    assert pcr.ParentChildIndex(str(tmp_path)).dense_source == "matriz_densa_desactualizada"
    other = tmp_path / "nodense"
    other.mkdir()
    _write_layer(other, with_dense=False)
    idx = pcr.ParentChildIndex(str(other))
    assert idx.dense is None and idx.score_children("judogi", [np.ones(3)])[1] is None


def test_misaligned_bm25_is_rejected(tmp_path):
    _write_layer(tmp_path)
    bm = json.loads((tmp_path / "bm25_index.json").read_text(encoding="utf-8"))
    bm["doc_ids"] = bm["doc_ids"][::-1]
    (tmp_path / "bm25_index.json").write_text(json.dumps(bm), encoding="utf-8")
    with pytest.raises(ValueError):
        pcr.ParentChildIndex(str(tmp_path))


def test_flag_and_weight_parsing(monkeypatch):
    monkeypatch.delenv("RRE_PARENT_CHILD", raising=False)
    assert pcr.parent_child_enabled() is True
    monkeypatch.setenv("RRE_PARENT_CHILD", "0")
    assert pcr.parent_child_enabled() is False
    monkeypatch.setenv("RRE_PARENT_CHILD_WEIGHT", "9")
    assert R.parent_child_weight() == 2.0
    monkeypatch.setenv("RRE_PARENT_CHILD_WEIGHT", "x")
    assert R.parent_child_weight() == R.PC_CHANNEL_WEIGHT


def test_index_is_cached_per_process(tmp_path):
    _write_layer(tmp_path)
    assert pcr.load_index(str(tmp_path)) is pcr.load_index(str(tmp_path))


def test_seven_subqueries_fit_the_hard_cap():
    import query_decomposition as QD
    assert QD.DEFAULT_MAX_SUBQUERIES == 7
    assert R.multi_event_budget(7) == (2, R.MULTI_EVENT_HARD_CAP)


# ------------------------------------------------------------------------------------------------ RRE real

@pytest.fixture(scope="module")
def rre():
    if not os.path.isfile(os.path.join(pcr.PARENT_CHILD_DIR, "children.jsonl")):
        pytest.skip("capa parent_child_v1 no generada")
    return R.ReasoningRetrievalEngine()


def test_rre_loads_channel_by_default_and_can_disable_it(rre, monkeypatch):
    assert rre.parent_child is not None and rre.parent_child_note.startswith("activo")
    monkeypatch.setenv("RRE_PARENT_CHILD", "0")
    off = R.ReasoningRetrievalEngine()
    assert off.parent_child is None
    assert "parent_child" not in off.retrieve("judogi colour white blue", top_k=3)


def test_retrieve_returns_full_parent_of_each_evidence_passage(rre):
    res = rre.retrieve("What happens if an athlete intentionally goes outside the contest area?", top_k=5)
    pc = res["parent_child"]
    parents = {p["chunk_id"]: p for p in pc["parents"]}
    for ev in res["evidence"]:
        for cid in ev["parent_chunk_ids"]:
            assert parents[cid]["text"] and ev["passage_id"] in parents[cid]["passage_ids"]
            assert parents[cid]["authority_level"] == 1
    for x in pc["cross_reference_expansion"]:
        assert x["passage_id"] in rre.passages_by_id and x["passage_id"] not in {e["passage_id"] for e in res["evidence"]}


def test_article_18_1_1_children_lead_the_parent_ranking(rre):
    ranked = rre.parent_child.search("intentionally go outside the contest area shido", ())
    assert ranked["parents"][0]["label"] == "18.1.1"
    assert ranked["parents"][0]["passage_ids"] == ["SOR-2026-08-P177-S193"]


def test_final_73kg_six_question_scenario_is_wide_and_brings_the_guide(rre):
    """Escenario de la final de -73 kg: agarre roto, contraataque, pie fuera, osaekomi tras el gong, resultado,
    revision. Solo estructura: todas las subconsultas cubiertas, evidencia SOR dentro del tope y contexto de la guia
    explicativa (nivel 2) como auxiliar."""
    subs = ["Athlete breaks the grip of the opponent with both hands",
            "Opponent immediately counterattacks and throws",
            "One foot of the thrower is outside the contest area during the throw",
            "Osaekomi is announced after the end-of-time signal",
            "What is the final result of the contest",
            "Can the coach request a CARE system review of the action"]
    res = rre.retrieve_multi_event("Final -73 kg: six linked situations", sub_queries=subs, balanced_budget=True)
    me, pc = res["multi_event"], res["parent_child"]
    assert me["uncovered_sub_ids"] == [] and len(res["evidence"]) <= R.MULTI_EVENT_HARD_CAP
    assert all(ev["passage_id"].startswith("SOR-2026-08-") for ev in res["evidence"])
    assert pc["wide_query"] is True and pc["ref_depth"] == R.PC_WIDE_REF_DEPTH
    assert any(a["doc_id"] == "EXPLANATORY_GUIDE" and a["authority_level"] == 2 for a in pc["auxiliary"])
    assert len(pc["auxiliary"]) <= R.PC_AUX_TOP_WIDE


def test_short_multi_event_query_is_not_wide(rre):
    res = rre.retrieve_multi_event("two events", sub_queries=["judogi colour", "osaekomi time for ippon"],
                                   balanced_budget=True)
    assert res["parent_child"]["wide_query"] is False
    assert len(res["parent_child"]["auxiliary"]) <= R.PC_AUX_TOP_MULTI
