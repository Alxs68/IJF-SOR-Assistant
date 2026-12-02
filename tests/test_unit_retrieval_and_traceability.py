"""Mision 8C: trazabilidad limitada a los pasajes citados y canal opcional de unidades article_units_v2 en RRE."""
import json
import os
import re
import sys

import numpy as np
import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
for _p in (ROOT, os.path.join(ROOT, "src")):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import rre_engine  # noqa: E402
from corpus_config import get_active_corpus_config  # noqa: E402
from llm_provider import MultiProviderLLMManager  # noqa: E402
from rag_engine import RagEngine, cited_traceability  # noqa: E402
from rre_engine import ReasoningRetrievalEngine, UnitRetrievalIndex  # noqa: E402
from src.data_context import DataContext  # noqa: E402

SOR_ID = re.compile(r"^SOR-[A-Za-z0-9]+-[A-Za-z0-9]+-P\d+-S\d+$")
BASE_DIR = os.path.join(ROOT, get_active_corpus_config()["data_dir"])
UNITS_DIR = rre_engine.UNIT_RETRIEVAL_DIR
P1, P2, P3, P4 = ("SOR-2026-08-P152-S179", "SOR-2026-08-P153-S181", "SOR-2026-08-P175-S191", "SOR-2026-08-P190-S197")


@pytest.fixture(scope="module")
def passages_by_id():
    return DataContext.for_base_dir(BASE_DIR).passages_by_id


def _kun(pid):
    return {"id_conocimiento": pid, "titulo": pid, "tipo": "REG"}


# ------------------------------------------------------------------ (a) trazabilidad filtrada
def test_traceability_keeps_only_cited_passages_in_citation_order():
    retrieved = [_kun(P1), _kun(P2), _kun(P3)]
    answer = f"La regla general [{P2}] tiene una excepcion [{P1}]({'https://x'})."
    structured = {"summary": f"Resumen [{P2}]", "limitations": f"Pasaje no entregado [{P4}]",
                  "citations": [{"passage_id": P3}]}  # declarado por el modelo pero no citado en el texto visible
    assert [k["id_conocimiento"] for k in cited_traceability(retrieved, answer, structured)] == [P2, P1]


def test_traceability_is_empty_without_citations():
    assert cited_traceability([_kun(P1)], "No hay informacion certificada.", {"summary": "Abstencion"}) == []


def test_rag_engine_reports_cited_traceability_and_keeps_full_retrieval(monkeypatch):
    engine = RagEngine(ROOT, llm_manager=MultiProviderLLMManager(gemini_api_key=None, groq_api_key=None))

    def ev(pid):
        page = int(pid.split("-P")[1].split("-")[0])
        return {"passage_id": pid, "title": "T", "article_id": "Article 7", "page": page, "text_original": "texto"}

    fake = {
        "status": "SUCCESS", "mode": "TEST", "response_origin": "TEST",
        "analysis": f"Osaekomi da ippon a los 20 segundos [{P1}].",
        "structured_answer": {"summary": f"Osaekomi da ippon a los 20 segundos [{P1}].",
                              "citations": [{"passage_id": P1}, {"passage_id": P2}]},
        "evidence": [ev(P1), ev(P2), ev(P3)],
        "related_passages": [dict(ev(P4), relation="references_article")],
    }
    monkeypatch.setattr(engine.ada, "analyze_situation", lambda *a, **k: fake)
    res = engine.query("osaekomi ippon")

    assert [k["id_conocimiento"] for k in res["retrieved_kuns_data"]] == [P1, P2, P3, P4]
    assert res["retrieved_kuns"] == [P1, P2, P3, P4]
    assert [k["id_conocimiento"] for k in res["traceability_kuns_data"]] == [P1]


def test_app_shows_the_cited_traceability():
    with open(os.path.join(ROOT, "app.py"), encoding="utf-8") as f:
        source = f.read()
    assert '"trazabilidad": res.get("traceability_kuns_data", retrieved_kuns)' in source


# ------------------------------------------------------------------ (b) canal de unidades v2
@pytest.fixture(scope="module")
def unit_index(passages_by_id):
    return UnitRetrievalIndex(UNITS_DIR, passages_by_id, dense_model=None)


def test_unit_index_covers_normative_units_and_windows_without_h1(unit_index, passages_by_id):
    assert len(unit_index.units) == 270 and unit_index.window_count == 441
    assert len(unit_index.non_normative_unit_ids) == 1
    h1 = unit_index.non_normative_unit_ids[0]
    with open(os.path.join(UNITS_DIR, "units.jsonl"), encoding="utf-8") as f:
        labels = {u["unit_id"]: u["article_label"] for u in map(json.loads, f)}
    assert labels[h1] == "H1.1"
    assert all(d["unit_id"] != h1 for d in unit_index.docs)
    pids = {pid for d in unit_index.docs for pid in d["passage_ids"]}
    assert pids and all(SOR_ID.match(p) and p in passages_by_id for p in pids)
    assert unit_index.dense_source == "precalculada"  # matriz versionada: no hace falta modelo denso


def test_unit_ranking_resolves_to_sor_passages(unit_index, passages_by_id):
    ranked = unit_index.rank_units(["osaekomi", "ippon", "seconds"])
    assert ranked and ranked[0]["reasons"][0] == "BUSQUEDA"
    scores = UnitRetrievalIndex.passage_scores(ranked)
    assert scores and all(SOR_ID.match(p) and p in passages_by_id for p in scores)
    assert max(scores.values()) == pytest.approx(1.0 / (rre_engine.UNIT_K_RRF + 1))


def _write_units(folder, units, windows=()):
    for name, rows in (("units.jsonl", units), ("search_windows.jsonl", windows)):
        (folder / name).write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")


def _unit(uid, text, pids, normative=True, refs=(), exceptions=()):
    return {"unit_id": uid, "text": text, "heading": text.split()[0], "original_passage_ids": list(pids),
            "is_normative": normative, "cross_refs": [{"target_unit_ids": list(refs)}] if refs else [],
            "exception_markers": [{"marker": m} for m in exceptions]}


def test_cross_refs_and_exceptions_boost_related_units(tmp_path):
    passages = {p: {} for p in (P1, P2, P3)}
    _write_units(tmp_path, [
        _unit("U-A", "alpha osaekomi rule", [P1], refs=["U-B"]),
        _unit("U-B", "gamma delta", [P2], exceptions=["unless"]),
        _unit("U-H", "alpha history", [P3], normative=False),
    ])
    index = UnitRetrievalIndex(str(tmp_path), passages)
    ranked = {u["unit_id"]: u for u in index.rank_units(["alpha"])}
    assert "U-H" not in ranked
    assert ranked["U-B"]["reasons"] == ["REMISION_DESDE:U-A", "EXCEPCION"]
    assert ranked["U-B"]["passage_ids"] == [P2] and ranked["U-B"]["best_doc"] is None
    assert set(UnitRetrievalIndex.passage_scores(index.rank_units(["alpha"]))) == {P1, P2}


def test_unknown_passage_ids_are_rejected(tmp_path):
    _write_units(tmp_path, [_unit("U-A", "alpha", ["SOR-2026-08-P999-S999"])])
    with pytest.raises(ValueError, match="no estan en el corpus"):
        UnitRetrievalIndex(str(tmp_path), {P1: {}})


class _FakeDense:
    backend = "onnx"

    def encode(self, texts, batch_size=32, normalize_embeddings=True):
        rng = np.random.default_rng(len(texts))
        m = rng.normal(size=(len(texts), 8)).astype(np.float32)
        return m / np.linalg.norm(m, axis=1, keepdims=True)


def _copy_units(target, crlf=False):
    for name in ("units.jsonl", "search_windows.jsonl"):
        raw = open(os.path.join(UNITS_DIR, name), "rb").read().replace(b"\r\n", b"\n")
        (target / name).write_bytes(raw.replace(b"\n", b"\r\n") if crlf else raw)


def _save_matrix(target, index, matrix, **overrides):
    np.save(target / rre_engine.UNIT_DENSE_MATRIX, matrix)
    meta = {"doc_ids": [d["doc_id"] for d in index.docs], "units_jsonl_sha256": index.units_sha256,
            "search_windows_jsonl_sha256": index.windows_sha256, **overrides}
    (target / rre_engine.UNIT_DENSE_META).write_text(json.dumps(meta), encoding="utf-8")


def test_dense_matrix_is_computed_with_the_active_backend_or_loaded_from_disk(tmp_path, passages_by_id):
    _copy_units(tmp_path)
    computed = UnitRetrievalIndex(str(tmp_path), passages_by_id, dense_model=_FakeDense())
    assert computed.dense_source == "calculada:onnx" and computed.dense_embeddings.shape == (711, 8)
    _save_matrix(tmp_path, computed, computed.dense_embeddings)
    _copy_units(tmp_path, crlf=True)  # git puede convertir los JSONL a CRLF: la matriz sigue siendo valida
    loaded = UnitRetrievalIndex(str(tmp_path), passages_by_id, dense_model=None)
    assert loaded.dense_source == "precalculada"
    assert np.array_equal(loaded.dense_embeddings, computed.dense_embeddings)


def test_stale_matrix_is_not_used(tmp_path, passages_by_id):
    _copy_units(tmp_path)
    index = UnitRetrievalIndex(str(tmp_path), passages_by_id, dense_model=_FakeDense())
    _save_matrix(tmp_path, index, index.dense_embeddings, units_jsonl_sha256="0" * 64)
    stale = UnitRetrievalIndex(str(tmp_path), passages_by_id, dense_model=None)
    assert stale.dense_embeddings is None
    assert stale.dense_source == "matriz en disco desactualizada; sin_modelo_denso"


def test_versioned_unit_matrix_is_loaded_from_disk_quickly(passages_by_id):
    import time
    with open(os.path.join(UNITS_DIR, rre_engine.UNIT_DENSE_META), encoding="utf-8") as f:
        meta = json.load(f)
    timings, index = [], None
    for _ in range(3):
        t0 = time.perf_counter()
        index = UnitRetrievalIndex(UNITS_DIR, passages_by_id, dense_model=None)
        timings.append(time.perf_counter() - t0)
    assert index.dense_source == "precalculada"
    assert min(timings) < 1.0
    m = index.dense_embeddings
    assert m.shape == (711, 384) and m.dtype == np.float32
    assert np.allclose(np.linalg.norm(m, axis=1), 1.0, atol=1e-4)
    assert meta["doc_ids"] == [d["doc_id"] for d in index.docs]
    assert meta["model"] == "sentence-transformers/all-MiniLM-L6-v2" and meta["backend"] == "torch"
    assert meta["onnx_equivalence"]["cos_min"] >= 0.9999


def test_rre_unit_retrieval_is_off_by_default(monkeypatch):
    monkeypatch.delenv("RRE_UNIT_RETRIEVAL", raising=False)
    rre = ReasoningRetrievalEngine(BASE_DIR)
    assert rre.unit_index is None
    rre.retrieve("osaekomi 20 seconds ippon")
    assert rre.last_unit_retrieval is None


def test_rre_unit_retrieval_adds_unit_scores_to_passages(monkeypatch, passages_by_id):
    monkeypatch.setenv("RRE_UNIT_RETRIEVAL", "1")
    # Sin calcular la matriz densa de unidades (lenta): basta el canal lexico para comprobar la integracion.
    monkeypatch.setattr(UnitRetrievalIndex, "_load_or_encode_dense", lambda self, model: (None, "test"))
    rre = ReasoningRetrievalEngine(BASE_DIR)
    assert rre.unit_index is not None and len(rre.unit_index.units) == 270
    res = rre.retrieve("osaekomi 20 seconds ippon")
    assert res["status"] == "SUCCESS"
    info = rre.last_unit_retrieval
    assert info["units"] and info["passage_scores"]
    assert all(SOR_ID.match(p) and p in passages_by_id for p in info["passage_scores"])
    assert all(SOR_ID.match(e["passage_id"]) for e in res["evidence"])
