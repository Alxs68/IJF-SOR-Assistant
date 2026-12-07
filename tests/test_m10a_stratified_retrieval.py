"""M10a - Recuperacion estratificada por capas de fuente y busqueda bilingue (offline: sin LLM, sin red, 0 tokens).

Capa sintetica (TEST_DOC nivel 1 + GUIDE nivel 2) para el contrato y los umbrales; la capa real
data/derived/parent_child_v1 para la tabla de roles, el multievento y el R@5 DEV del estrato SOR (>= 0.790).
"""
import json
import os
import sys

import numpy as np
import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
for _p in (ROOT, os.path.join(ROOT, "src"), os.path.join(ROOT, "scripts"), os.path.join(ROOT, "tests")):
    if _p not in sys.path:
        sys.path.insert(0, _p)
from src import corpus_manifest as cm  # noqa: E402
from src import parent_child_retriever as pcr  # noqa: E402
from src import rre_engine as R  # noqa: E402
from test_parent_child_retrieval import _passages, _write_layer  # noqa: E402

PRIMARY, COMP = pcr.STRATUM_PRIMARY, pcr.STRATUM_COMPLEMENTARY


@pytest.fixture
def layer(tmp_path):
    parents, children = _write_layer(tmp_path)
    channel = pcr.ParentChildChannel(pcr.ParentChildIndex(str(tmp_path)), _passages(parents))
    vocab = sorted({t for c in children for t in pcr.tokenize(c["text"])})
    return channel, vocab


def _embed(vocab, text):
    """Vector en el espacio bolsa-de-palabras de la matriz densa sintetica."""
    toks = set(pcr.tokenize(text))
    v = np.array([1.0 if t in toks else 0.0 for t in vocab], dtype=np.float32)
    return v / (np.linalg.norm(v) or 1.0)


def _dense_variants(vocab, query_en, query_es=None):
    variants = pcr.query_variants(query_en, query_es)
    for v in variants:
        if v["dense"]:
            v["embedding"] = _embed(vocab, v["text"])
    return variants


# ------------------------------------------------------------------------------------------- estratos por rol
def test_strata_come_from_the_manifest_role_table():
    manifest = cm.load_manifest()
    for level, entry in cm.role_table(manifest).items():
        expected = PRIMARY if entry["decisive"] else COMP
        assert pcr.stratum_for_level(level, manifest) == expected
    assert pcr.stratum_for_level(2, None) == COMP and pcr.stratum_for_level(1, None) == PRIMARY


def test_children_are_partitioned_by_stratum_without_duplicating_the_index(layer):
    channel, _ = layer
    idx = channel.index
    rows = np.concatenate(list(idx.stratum_rows.values()))
    assert sorted(rows.tolist()) == list(range(len(idx.child_order)))       # particion exacta, una sola matriz
    for pid, p in idx.parents.items():
        assert idx.parent_stratum[pid] == (PRIMARY if p["doc_id"] == "TEST_DOC" else COMP)
        assert idx.parent_role[pid] == cm.level_role(p["authority_level"])["role"]


def test_rrf_is_fused_inside_each_stratum(layer):
    channel, vocab = layer
    idx = channel.index
    bm, sims = idx.score_children("referee shows osaekomi with the arm", [_embed(vocab, "osaekomi arm")])
    ranked = idx.rank_strata(bm, sims)
    assert set(ranked) == {PRIMARY, COMP}
    for st, ranking in ranked.items():
        assert ranking and all(cid in idx.stratum_members[st] for cid, _ in ranking)
        assert ranking[0][1] == pytest.approx(2.0 / (pcr.PC_K_RRF + 1), rel=0.5)  # top del estrato, no global


# ------------------------------------------------------------------------------------- admision por pertinencia
def test_admitted_complementary_context_carries_the_m10a_contract(layer):
    channel, vocab = layer
    res = channel.search("referee shows osaekomi with the arm",
                         variants=_dense_variants(vocab, "referee shows osaekomi with the arm"))
    assert res["auxiliary"], res["admission"]
    for n, aux in enumerate(res["auxiliary"], 1):
        assert aux["aux_ref"] == f"AUX-{n}"
        assert aux["stratum"] == COMP and aux["doc_id"] == "GUIDE"
        assert aux["role"] == "DOCTRINA_INTERPRETATIVA"
        assert "technical_en" in aux["matched_variants"]
        adm = aux["admission"]
        assert adm["basis"] == "dense" and adm["similarity"] >= adm["threshold"]
        assert adm["threshold"] >= pcr.PC_COMP_MIN_SIM
    assert all(pid.startswith("T-P") for pid in res["passage_scores"])        # nunca evidencia SOR


def test_irrelevant_query_admits_no_filler(layer):
    channel, vocab = layer
    res = channel.search("judogi white blue", variants=_dense_variants(vocab, "judogi white blue"))
    assert res["parents"] and res["auxiliary"] == []
    assert res["admission"]["admitted"] == 0


def test_relative_threshold_rejects_complementary_far_below_the_best_sor(layer, monkeypatch):
    channel, vocab = layer
    variants = _dense_variants(vocab, "referee shows osaekomi with the arm")
    monkeypatch.setattr(pcr, "PC_COMP_ALPHA", 5.0)                          # umbral relativo inalcanzable
    res = channel.search("referee shows osaekomi with the arm", variants=variants)
    assert res["auxiliary"] == [] and res["admission"]["threshold"] > 1.0


def test_absolute_floor_rejects_weak_matches(layer, monkeypatch):
    channel, vocab = layer
    monkeypatch.setattr(pcr, "PC_COMP_ALPHA", 0.0)
    monkeypatch.setattr(pcr, "PC_COMP_MIN_SIM", 0.99)
    res = channel.search("referee arm", variants=_dense_variants(vocab, "referee arm"))
    assert res["auxiliary"] == []


def test_without_vectors_admission_falls_back_to_relative_bm25(layer):
    channel, _ = layer
    res = channel.search("referee shows osaekomi with the arm")
    assert res["admission"]["basis"] == "bm25"
    assert res["auxiliary"] and res["auxiliary"][0]["admission"]["basis"] == "bm25"


def test_k_comp_caps_the_admitted_list(layer, monkeypatch):
    channel, vocab = layer
    monkeypatch.setattr(pcr, "PC_COMP_ALPHA", 0.0)
    monkeypatch.setattr(pcr, "PC_COMP_MIN_SIM", 0.0)
    variants = _dense_variants(vocab, "referee shows osaekomi with the arm")
    assert len(channel.search("referee shows osaekomi", variants=variants, aux_top=1)["auxiliary"]) <= 1


# ------------------------------------------------------------------------------------------------- bilingue
def test_query_variants_cover_spanish_original_projection_and_concepts():
    variants = {v["name"]: v for v in pcr.query_variants("head first landing", "Se tiró de cabeza, un clavado")}
    assert variants["technical_en"]["lexical"] and variants["technical_en"]["dense"]
    assert variants["original_es"]["lexical"] and not variants["original_es"]["dense"]  # MiniLM solo lee ingles
    assert variants["original_es"]["strata"] == [COMP]                    # el SOR conserva su entrada calibrada
    assert {"head", "diving"} <= set(variants["lexicon_en"]["text"].split())
    concept = [v for n, v in variants.items() if n.startswith("concept_en:")]
    assert concept and all(v["dense"] and not v["lexical"] and v["strata"] == [COMP] for v in concept)
    assert all(v["text"].startswith("head first landing (") for v in concept)    # concepto, no traduccion literal


def test_projection_folds_accents_and_reports_domains():
    terms, domains = pcr.project_es_en("El ÁRBITRO señala inmovilización con el brazo")
    assert {"referee", "osaekomi", "arm"} <= set(" ".join(terms).split())
    _, head_domains = pcr.project_es_en("se lanzó de cabeza en un clavado")
    assert head_domains and head_domains[0] == "HEAD_AND_SPINE"


def test_same_language_query_adds_no_spanish_variant():
    names = [v["name"] for v in pcr.query_variants("osaekomi time", "Osaekomi time")]
    assert "original_es" not in names


def test_bm25_union_reaches_documents_through_the_spanish_projection(layer):
    channel, _ = layer
    lost = channel.search("zzzz qqqq")
    assert lost["parents"] == [] and lost["auxiliary"] == []
    found = channel.search("zzzz qqqq", variants=pcr.query_variants("zzzz qqqq", "el árbitro señala inmovilización "
                                                                                   "con el brazo"))
    assert found["auxiliary"] and found["auxiliary"][0]["doc_id"] == "GUIDE"
    assert "lexicon_en" in found["auxiliary"][0]["matched_variants"]


def test_concept_variants_do_not_reorder_the_primary_stratum(layer):
    channel, vocab = layer
    base = _dense_variants(vocab, "referee shows osaekomi with the arm")
    noisy = base + [{"name": "concept_en:x", "text": "judogi white blue", "lexical": False, "dense": True,
                     "strata": [COMP], "embedding": _embed(vocab, "judogi white blue")}]
    a = channel.search("q", variants=base)
    b = channel.search("q", variants=noisy)
    assert a["passage_scores"] == b["passage_scores"]


# ------------------------------------------------------------------------------------------------ capa real
@pytest.fixture(scope="module")
def rre():
    if not os.path.isfile(os.path.join(pcr.PARENT_CHILD_DIR, "children.jsonl")):
        pytest.skip("capa parent_child_v1 no generada")
    for k in ("GEMINI_API_KEY", "GEMINI_API_KEY_FREE", "GEMINI_API_KEY_PAID", "GOOGLE_API_KEY", "GROQ_API_KEY"):
        os.environ.pop(k, None)
    return R.ReasoningRetrievalEngine(enable_ood_detector=True)


def test_real_retrieve_reports_variants_and_admission(rre):
    res = rre.retrieve("referee shows osaekomi signal with the arm", top_k=5,
                       domain_query="¿Cómo señala el árbitro la inmovilización con el brazo?")
    pc = res["parent_child"]
    assert {"technical_en", "original_es", "lexicon_en"} <= set(pc["variants"])
    assert pc["admission"]["threshold"] >= pcr.PC_COMP_MIN_SIM
    assert len(pc["auxiliary"]) <= pcr.PC_AUX_TOP
    for n, aux in enumerate(pc["auxiliary"], 1):
        assert aux["aux_ref"] == f"AUX-{n}" and aux["stratum"] == COMP and aux["authority_level"] > 1
        assert aux["role"] == cm.level_role(aux["authority_level"])["role"]


def test_real_multi_event_renumbers_aux_refs(rre):
    subs = ["Athlete breaks the grip of the opponent with both hands", "Opponent immediately counterattacks",
            "One foot of the thrower is outside the contest area", "Osaekomi is announced after the end signal",
            "Can the coach request a CARE system review"]
    pc = rre.retrieve_multi_event("five linked situations", sub_queries=subs, balanced_budget=True)["parent_child"]
    assert pc["wide_query"] is True and len(pc["auxiliary"]) <= R.PC_AUX_TOP_WIDE
    assert [a["aux_ref"] for a in pc["auxiliary"]] == [f"AUX-{n}" for n in range(1, len(pc["auxiliary"]) + 1)]


def test_dev_r5_of_the_primary_stratum_stays_at_baseline(rre):
    """R@5 DEV (benchmark_v2, metodo F5, 62 consultas DICT/LLM de fase11) >= 0.790. Solo dev.jsonl: test_sealed
    no se abre."""
    dev = os.path.join(ROOT, "data", "eval", "benchmark_v2", "splits", "dev.jsonl")
    diag = os.path.join(ROOT, "data", "eval", "fase11", "diag_retrieval_dev.json")
    try:
        from experimental.benchmark_access import expand
    except ImportError:
        pytest.skip("experimental.benchmark_access no disponible")
    if not (os.path.isfile(dev) and os.path.isfile(diag)):
        pytest.skip("DEV de benchmark_v2 no disponible")
    with open(dev, encoding="utf-8") as fh:
        items = {it["id"]: it for it in (json.loads(line) for line in fh if line.strip())}
    with open(diag, encoding="utf-8") as fh:
        per_query = json.load(fh)["per_query"]
    hits = total = 0
    for q in per_query:
        it = items.get(q["id"])
        if not it or it["auto_labels"]["expected_behavior"] != "RESPONDER" or not it["minimum_evidence"]:
            continue
        r = rre.retrieve(q["query_used"], top_k=5, domain_query=it["text"])
        bundle = {e["passage_id"] for e in r.get("evidence", []) + r.get("related_passages", [])}
        total += 1
        hits += all(expand(a["passage_ids"]) & bundle for a in it["minimum_evidence"])
    assert total == 62
    assert round(hits / total, 3) >= 0.790, f"R@5 DEV {hits}/{total}"
