"""DataContext: el corpus y el grafo se leen una vez y todos los motores comparten los mismos objetos."""
import builtins
import gc
import importlib
import json
import os
import sys
from collections import Counter

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
for _p in (ROOT, os.path.join(ROOT, "src")):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from src.data_context import DataContext, GRAPH_FILENAME, PASSAGES_FILENAME
from ada_assistant import ArbitrationDecisionAssistant
from corpus_config import get_active_corpus_config
from llm_provider import MultiProviderLLMManager
from rag_engine import RagEngine
from rre_engine import ReasoningRetrievalEngine

BASE_DIR = os.path.join(ROOT, get_active_corpus_config()["data_dir"])


@pytest.fixture(autouse=True)
def _clean_cache():
    DataContext.clear_cache()
    yield
    DataContext.clear_cache()


@pytest.fixture
def file_reads(monkeypatch):
    """Cuenta las aperturas de los dos archivos del corpus en todo el proceso."""
    counts = Counter()
    real_open = builtins.open

    def counting_open(file, *args, **kwargs):
        if isinstance(file, (str, os.PathLike)):
            name = os.path.basename(os.fspath(file))
            if name in (PASSAGES_FILENAME, GRAPH_FILENAME):
                counts[name] += 1
        return real_open(file, *args, **kwargs)

    monkeypatch.setattr(builtins, "open", counting_open)
    return counts


def _local_llm():
    return MultiProviderLLMManager(gemini_api_key=None, groq_api_key=None)


def _write_corpus(folder, ids=("A", "B"), edges=(("A", "B"),)):
    passages = [{"passage_id": i, "heading_path": ["Chapter"], "text_original": f"text {i}"} for i in ids]
    (folder / PASSAGES_FILENAME).write_text(json.dumps(passages), encoding="utf-8")
    (folder / GRAPH_FILENAME).write_text(
        json.dumps({"edges": [{"source": s, "target": t} for s, t in edges]}), encoding="utf-8")


# ------------------------------------------------------------------ motores
def test_rag_engine_shares_one_context_and_reads_each_file_once(file_reads):
    engine = RagEngine(ROOT, llm_manager=_local_llm())
    ctx = engine.data_context

    assert file_reads == {PASSAGES_FILENAME: 1, GRAPH_FILENAME: 1}
    assert engine.ada.data_context is ctx
    assert engine.rre is engine.ada.rre
    assert engine.rre.data_context is ctx
    assert engine.rre.passages is ctx.passages
    assert engine.rre.passages_by_id is ctx.passages_by_id
    assert engine.rre.graph_edges is ctx.graph_edges
    assert engine.rre.stitcher.passages_by_id is ctx.passages_by_id
    assert engine.kg is ctx.knowledge_graph
    assert len(ctx.passages) == len(ctx.passages_by_id) == len(engine.kg.nodes) == 385


def test_text_is_not_duplicated_between_passages_and_graph(file_reads):
    engine = RagEngine(ROOT, llm_manager=_local_llm())
    for pid, passage in engine.rre.passages_by_id.items():
        assert engine.kg.nodes[pid]["contenido_traduccion"] is passage["text_original"], pid


def test_second_engine_reuses_the_live_context(file_reads):
    first = RagEngine(ROOT, llm_manager=_local_llm())
    second = ArbitrationDecisionAssistant(base_dir=BASE_DIR, llm_manager=_local_llm())
    assert second.data_context is first.data_context
    assert file_reads == {PASSAGES_FILENAME: 1, GRAPH_FILENAME: 1}


def test_explicit_context_is_used_by_every_engine(file_reads):
    ctx = DataContext.for_base_dir(BASE_DIR)
    engine = RagEngine(ROOT, llm_manager=_local_llm(), data_context=ctx)
    assert engine.data_context is engine.ada.data_context is engine.rre.data_context is ctx
    assert file_reads == {PASSAGES_FILENAME: 1, GRAPH_FILENAME: 1}


def test_rre_alone_does_not_build_the_knowledge_graph():
    rre = ReasoningRetrievalEngine(BASE_DIR)
    assert rre.data_context._knowledge_graph is None


def test_rre_rejects_a_context_from_another_corpus(tmp_path):
    _write_corpus(tmp_path)
    with pytest.raises(ValueError, match="DataContext incompatible"):
        ReasoningRetrievalEngine(BASE_DIR, data_context=DataContext.for_base_dir(str(tmp_path)))


def test_retrieval_does_not_mutate_the_shared_data():
    engine = RagEngine(ROOT, llm_manager=_local_llm())
    ctx = engine.data_context

    def snapshot():
        kg = ctx.knowledge_graph
        return json.dumps([ctx.passages, ctx.graph_edges, kg.nodes, kg.edges, kg.in_edges], sort_keys=True)

    before = snapshot()
    for query in ("puede usar defensa con la cabeza", "cadetes estrangulacion desmayo", "medidas de la manga del judogi"):
        engine.rre.retrieve(query)
        engine.ada.analyze_situation(query)
    assert snapshot() == before


# ------------------------------------------------------------------ cache
def test_cache_is_keyed_by_normalized_path(tmp_path):
    _write_corpus(tmp_path)
    other = tmp_path / "other"
    other.mkdir()
    _write_corpus(other, ids=("X",), edges=())
    a = DataContext.for_base_dir(str(tmp_path))
    assert DataContext.for_base_dir(os.path.join(str(other), "..")) is a
    b = DataContext.for_base_dir(str(other))
    assert b is not a and list(b.passages_by_id) == ["X"]


def test_changed_file_is_reloaded_and_live_context_is_kept(tmp_path):
    _write_corpus(tmp_path)
    old = DataContext.for_base_dir(str(tmp_path))
    _write_corpus(tmp_path, ids=("A", "B", "C"))
    new = DataContext.for_base_dir(str(tmp_path))
    assert new is not old
    assert (len(old.passages), len(new.passages)) == (2, 3)


def test_clear_cache_forces_a_new_load(tmp_path):
    _write_corpus(tmp_path)
    first = DataContext.for_base_dir(str(tmp_path))
    DataContext.clear_cache()
    assert DataContext.for_base_dir(str(tmp_path)) is not first


def test_unused_context_is_released(tmp_path):
    _write_corpus(tmp_path)
    ctx = DataContext.for_base_dir(str(tmp_path))
    assert len(DataContext._cache) == 1
    del ctx
    gc.collect()
    assert len(DataContext._cache) == 0


def test_missing_graph_is_tolerated_and_missing_passages_raise(tmp_path):
    with pytest.raises(FileNotFoundError):
        DataContext.for_base_dir(str(tmp_path))
    _write_corpus(tmp_path)
    (tmp_path / GRAPH_FILENAME).unlink()
    assert DataContext.for_base_dir(str(tmp_path)).graph_edges == []


def test_both_import_names_are_the_same_module():
    assert importlib.import_module("data_context") is importlib.import_module("src.data_context")
    assert importlib.import_module("data_context").DataContext is DataContext
