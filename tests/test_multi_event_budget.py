"""M2 - recuperacion por subconsultas: presupuesto proporcional, paralelismo controlado, deduplicacion en cascada y
cobertura (sin red; el RRE se simula salvo en la integracion con ADA)."""

from __future__ import annotations

import json
import sys
import threading
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
for _p in (ROOT, ROOT / "src"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

import rre_engine as R  # noqa: E402

# ---------------------------------------------------------------------------
# Presupuesto
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("n,expected", [(1, (10, 10)), (2, (5, 10)), (3, (4, 10)), (4, (3, 10)), (5, (2, 10)),
                                        (6, (2, 12)), (8, (2, 12)), (0, (10, 10))])
def test_budget_is_proportional_with_minimum_and_hard_cap(n, expected):
    assert R.multi_event_budget(n) == expected


def test_workers_are_limited_to_three(monkeypatch):
    monkeypatch.delenv("RRE_MULTI_EVENT_WORKERS", raising=False)
    assert R.multi_event_workers() == 3
    for raw, val in (("1", 1), ("2", 2), ("9", 3), ("0", 1), ("x", 3)):
        monkeypatch.setenv("RRE_MULTI_EVENT_WORKERS", raw)
        assert R.multi_event_workers() == val


def test_m2_components_contain_no_hardcoded_sor_rules():
    import inspect
    import re
    components = [R.multi_event_budget, R.multi_event_workers, R.text_similarity, R._article_page_key,
                  R._CascadeDeduplicator, R.ReasoningRetrievalEngine._retrieve_balanced_subqueries]
    forbidden = [r"SOR-2026-08-P\d+", r"\bArt(?:icle|\.|iculo)\s*\d+", r"\bpage\s*==\s*\d+",
                 r"\b(?:ippon|waza-ari|yuko|shido|hansoku-make|osaekomi|toketa|matte|hajime)\b"]
    for fn in components:
        src = inspect.getsource(fn)
        for pat in forbidden:
            assert not re.search(pat, src, re.IGNORECASE), (pat, fn.__qualname__)


# ---------------------------------------------------------------------------
# Deduplicacion en cascada
# ---------------------------------------------------------------------------

WORDS = [f"palabra{i}" for i in range(400)]


def _text(start, n=40, extra=()):
    return " ".join(WORDS[start:start + n] + list(extra))


def _p(pid, text, art=None, page=None):
    return {"passage_id": pid, "text_original": text, "article_id": art, "page": page}


def test_cascade_rules_id_similarity_and_article_page():
    d = R._CascadeDeduplicator()
    a = _p("A", _text(0), "Article 6", 152)
    d.add(a)
    assert d.duplicate_of(_p("A", "otro texto")) == ("A", "id")
    near = _p("B", _text(0, 40, extra=["nueva"]))            # 40 de 41 palabras iguales (0.976)
    assert d.duplicate_of(near) == ("A", "similitud")
    far = _p("C", _text(0, 20) + " " + _text(200, 20))       # 20 de 40 (0.5)
    assert d.duplicate_of(far) == (None, None)
    same_place = _p("D", _text(300), "article 6", 152)       # texto distinto, mismo articulo y pagina
    assert d.duplicate_of(same_place) == ("A", "articulo_pagina")
    other_page = _p("E", _text(300), "Article 6", 153)
    assert d.duplicate_of(other_page) == (None, None)


def test_similarity_threshold_is_85_percent():
    base = set(WORDS[:100])
    assert R.text_similarity(base, set(WORDS[:85]) | set(WORDS[200:215])) == pytest.approx(0.85)
    assert R.text_similarity(base, set(WORDS[:84]) | set(WORDS[200:216])) < R.DEDUP_SIMILARITY
    assert R.text_similarity(set(), base) == 0.0


# ---------------------------------------------------------------------------
# Seleccion por turnos, cobertura y paralelismo (RRE simulado)
# ---------------------------------------------------------------------------


class _FakeRRE(R.ReasoningRetrievalEngine):
    """RRE sin corpus: retrieve() devuelve listas preparadas por consulta y registra la concurrencia."""

    def __init__(self, by_query, delay=0.0, fail=()):
        self.by_query = by_query
        self.delay = delay
        self.fail = set(fail)
        self.calls = []
        self.active = 0
        self.max_active = 0
        self._lock = threading.Lock()
        self.operating_mode = "HYBRID"
        self.degradation_reason = None
        self.source_sha256_verified = True

    def retrieve(self, query, top_k=5, expand_graph=True, domain_query=None, **kw):
        with self._lock:
            self.calls.append((query, top_k, threading.current_thread().name))
            self.active += 1
            self.max_active = max(self.max_active, self.active)
        try:
            if self.delay:
                time.sleep(self.delay)
            if query in self.fail:
                raise RuntimeError("fallo simulado")
            ev = [dict(e) for e in self.by_query.get(query, [])][:top_k]
            return {"status": "SUCCESS" if ev else "ABSTAIN", "evidence": ev, "related_passages": [],
                    "clause_hits": []}
        finally:
            with self._lock:
                self.active -= 1


def _lists(n_subs, per=6, start=0):
    """n subconsultas con pasajes propios y textos distintos (sin duplicados)."""
    out = {"base": [_p(f"B{j}", _text(380 - j * 2, 10), f"9{j}", 900 + j) for j in range(3)]}
    for i in range(n_subs):
        out[f"s{i}"] = [_p(f"S{i}-{j}", _text(start + (i * per + j) * 3, 3, extra=[f"u{i}{j}"] * 0) + f" t{i}x{j}",
                           f"{i}.{j}", 10 * i + j) for j in range(per)]
    return out


def _run(rre, n, **kw):
    subs = [f"s{i}" for i in range(n)]
    per_k, total = R.multi_event_budget(n)
    return rre.retrieve_multi_event("base", sub_queries=subs, top_k=5, max_merged_evidence=total, sub_top_k=per_k,
                                    balanced_budget=True, sub_ids=[f"Q{i + 1}" for i in range(n)], **kw)


@pytest.mark.parametrize("n", [2, 3, 4, 5, 6])
def test_round_robin_fills_budget_and_covers_every_subquery(n):
    rre = _FakeRRE(_lists(n))
    res = _run(rre, n)
    per_k, total = R.multi_event_budget(n)
    ev = res["evidence"]
    assert len(ev) == total <= R.MULTI_EVENT_HARD_CAP
    me = res["multi_event"]
    assert me["mode"] == "balanced_budget" and me["budget"]["per_sub_k"] == per_k and me["budget"]["total"] == total
    assert me["uncovered_sub_ids"] == []
    counts = {sid: len(pids) for sid, pids in me["coverage"].items()}
    assert min(counts.values()) >= min(per_k, total // n) and max(counts.values()) - min(counts.values()) <= 1
    # Reparto por turnos: los primeros n pasajes son el mejor de cada subconsulta, en orden.
    assert [e["passage_id"] for e in ev[:n]] == [f"S{i}-0" for i in range(n)]
    assert all(e["matched_sub_ids"] for e in ev)
    # M17: cada subconsulta pide per_k + (FAMILY_LOOKAHEAD - 1) candidatos (ventana de familias); aporta como maximo per_k.
    fetch_k = per_k + (R.FAMILY_LOOKAHEAD - 1 if R.family_diversity_enabled() else 0)
    assert [q for q, k, _ in rre.calls if q != "base"] and all(k == fetch_k for q, k, _ in rre.calls if q != "base")


def test_duplicate_top_passage_still_gives_the_subquery_its_own_evidence():
    lists = _lists(2)
    shared = lists["s0"][0] = _p("S0-0", _text(200, 40), "0.0", 0)
    lists["s1"][0] = _p("DUP", _text(200, 40, extra=["extra"]), "77", 770)     # casi identico al de Q1 (40/41)
    lists["s1"][1] = _p("SAMEPLACE", _text(390, 9), shared["article_id"], shared["page"])  # mismo art. y pag.
    res = _run(_FakeRRE(lists), 2)
    pids = [e["passage_id"] for e in res["evidence"]]
    assert "DUP" not in pids and "SAMEPLACE" not in pids
    assert len(pids) == len(set(pids)) == 10
    by_pid = {e["passage_id"]: e for e in res["evidence"]}
    assert by_pid[shared["passage_id"]]["matched_sub_ids"] == ["Q1", "Q2"]   # Q2 tambien queda cubierta por el
    assert res["multi_event"]["coverage"]["Q2"][0] == shared["passage_id"]
    assert "S1-2" in pids                                                    # Q2 recibe su siguiente pasaje propio
    rules = {d["passage_id"]: d["rule"] for d in res["multi_event"]["dedup_dropped"]}
    assert rules == {"DUP": "similitud", "SAMEPLACE": "articulo_pagina"}


def test_related_passages_never_repeat_selected_evidence():
    lists = _lists(2)
    rre = _FakeRRE(lists)
    orig = rre.retrieve

    def _with_related(query, **kw):
        res = orig(query, **kw)
        res["related_passages"] = [dict(lists["s0"][0], passage_id="REL-DUP"),
                                   _p("REL-OK", _text(10, 5) + " distinto", "50", 500)]
        return res

    rre.retrieve = _with_related
    res = _run(rre, 2)
    assert [r["passage_id"] for r in res["related_passages"]] == ["REL-OK"]


def test_short_lists_are_completed_with_global_evidence():
    lists = {"base": [_p(f"B{j}", _text(300 + j * 12, 10), f"9{j}", 900 + j) for j in range(5)],
             "s0": [_p("X0", _text(0, 10), "1", 1)], "s1": [_p("X1", _text(50, 10), "2", 2)]}
    res = _run(_FakeRRE(lists), 2)
    pids = [e["passage_id"] for e in res["evidence"]]
    assert pids[:2] == ["X0", "X1"] and pids[2:] == [f"B{j}" for j in range(5)]
    assert all(e["matched_sub_ids"] == [] for e in res["evidence"][2:])


def test_parallel_retrieval_uses_at_most_three_threads_after_the_global_query(monkeypatch):
    monkeypatch.delenv("RRE_MULTI_EVENT_WORKERS", raising=False)
    rre = _FakeRRE(_lists(6), delay=0.05)
    _run(rre, 6)
    assert rre.calls[0][0] == "base" and rre.calls[0][2] == threading.current_thread().name
    assert 1 < rre.max_active <= 3
    assert {t for q, _, t in rre.calls[1:]} and all(t.startswith("rre-sub") for q, _, t in rre.calls[1:])


def test_single_worker_runs_sequentially(monkeypatch):
    monkeypatch.setenv("RRE_MULTI_EVENT_WORKERS", "1")
    rre = _FakeRRE(_lists(4), delay=0.01)
    _run(rre, 4)
    assert rre.max_active == 1


def test_failed_subquery_does_not_break_the_others():
    rre = _FakeRRE(_lists(3), fail={"s1"})
    res = _run(rre, 3)
    me = res["multi_event"]
    assert me["uncovered_sub_ids"] == ["Q2"] and "Q2" in me["subquery_errors"]
    assert me["coverage"]["Q1"] and me["coverage"]["Q3"]


def test_legacy_multi_event_path_is_unchanged_without_balanced_budget():
    rre = _FakeRRE(_lists(2))
    res = rre.retrieve_multi_event("base", sub_queries=["s0", "s1"], top_k=5, max_merged_evidence=7, sub_top_k=4)
    assert "mode" not in res["multi_event"] and len(res["evidence"]) <= 7
    assert all(t == threading.current_thread().name for _, _, t in rre.calls)


# ---------------------------------------------------------------------------
# Integracion con ADA (RRE real, modelo simulado)
# ---------------------------------------------------------------------------


@pytest.fixture(scope="module")
def engine():
    from llm_provider import MultiProviderLLMManager
    from rag_engine import RagEngine
    return RagEngine(str(ROOT), llm_manager=MultiProviderLLMManager(gemini_api_key=None, groq_api_key=None))


SUBS_ES = [
    ("¿Cuánto dura un combate de la categoría senior?", "What is the duration of a senior contest?"),
    ("¿Qué ocurre si hay empate al final del tiempo?", "What happens if scores are equal at the end of regular time?"),
    ("¿Cuándo se anuncia osaekomi?", "When is osaekomi announced?"),
    ("¿Qué sanción corresponde a una acción contra el espíritu del judo?",
     "What is the penalty for an action against the spirit of judo?"),
    ("¿Qué zonas del tatami son válidas?", "Which zones of the competition area are valid?"),
    ("¿Cuál es el tamaño del área de competición?", "What are the dimensions of the competition area?"),
]


def _decomp(n):
    subs = [{"id": f"Q{i + 1}", "kind": "explicit", "depends_on": "", "source_span": es, "question_es": es,
             "technical_en": en} for i, (es, en) in enumerate(SUBS_ES[:n])]
    return json.dumps({"sub_queries": subs, "is_compound": n > 1,
                       "search_query_en": " ".join(en for _, en in SUBS_ES[:n])})


@pytest.mark.parametrize("n", [3, 6])
def test_ada_delivers_the_same_deduplicated_budgeted_bundle_to_the_generator(engine, monkeypatch, n):
    monkeypatch.setenv("ADA_QUERY_DECOMPOSITION", "1")
    ada = engine.ada
    prompts = []

    def _fake_llm(prompt):
        prompts.append(prompt)
        return json.dumps({"summary": "test", "answerability": "EVIDENCIA_INSUFICIENTE"}), {"successful_provider": "M"}

    monkeypatch.setattr(ada, "_call_decomposition_llm", lambda p: (_decomp(n), {}))
    monkeypatch.setattr(ada, "_call_llm", _fake_llm)
    res = ada.analyze_situation(" ".join(es for es, _ in SUBS_ES[:n]), top_k=5)
    per_k, total = R.multi_event_budget(n)
    me = res["multi_event"]
    assert me["mode"] == "balanced_budget" and me["budget"]["total"] == total
    ev, rel = res["evidence"], res["related_passages"]
    assert 0 < len(ev) <= total and len(ev) + len(rel) <= R.MULTI_EVENT_HARD_CAP
    pids = [e["passage_id"] for e in ev + rel]
    assert len(pids) == len(set(pids))
    d = R._CascadeDeduplicator()
    for e in ev:
        assert d.duplicate_of(e) == (None, None)
        d.add(e)
    assert all("matched_sub_ids" in e for e in ev)
    assert len({s for e in ev for s in e["matched_sub_ids"]}) >= 2
    assert prompts and all(pid in prompts[-1] for pid in pids)


# ---------------------------------------------------------------------------
# M0: nodo correlativo por remision del grafo (solo estructura)
# ---------------------------------------------------------------------------

CLAUSE_HI = ("Applying the restricted action from the standing position with a higher risk of injury where the "
             "opponent has no possibility to escape will be penalised with the heavy consequence.")
CLAUSE_LO = ("Applying the restricted action from the standing position with a lower risk of injury where the "
             "opponent has the possibility to escape will be penalised with the light consequence.")


class _GraphRRE(_FakeRRE):
    """_FakeRRE con corpus minimo y grafo: X remite al articulo Y (arista hacia su primer pasaje)."""

    def __init__(self, by_query):
        super().__init__(by_query)
        self.passages = [
            _p("X1", f"Heavy list. 5. a) {CLAUSE_HI} See also Article Y - list of light consequences.", "Article X", 10),
            _p("Y0", "Article Y Light consequences. General introduction of the light consequence list.", "Article Y", 5),
            _p("Y1", f"Light list. 29. {CLAUSE_LO}", "Article Y", 6),
            _p("Y2", _text(200), "Article Y", 7),
        ]
        self.passages_by_id = {p["passage_id"]: p for p in self.passages}
        self.graph_adj = {"X1": [{"target": "Y0", "relation": "references_article"}]}


def test_correlated_node_is_the_parallel_clause_of_the_referenced_article():
    eng = _GraphRRE({})
    nodes = eng._correlated_nodes("X1")
    assert [n["passage_id"] for n in nodes] == ["Y1"]                    # ni el encabezado Y0 ni el ajeno Y2
    assert nodes[0]["relation"] == "correlated_reference" and nodes[0]["correlation"] >= R.CORRELATION_MIN
    assert eng._correlated_nodes("Y1") == []                             # sin remision, sin correlativo
    assert _FakeRRE({})._correlated_nodes("X1") == []                    # motor sin grafo: nada


def test_balanced_fill_adds_correlated_node_before_global_and_inherits_subqueries():
    x1 = _p("X1", f"Heavy list. 5. a) {CLAUSE_HI} See also Article Y - list.", "Article X", 10)
    eng = _GraphRRE({"s1": [x1], "s2": [_p("B", _text(100), "Article 2", 2)]})
    base = {"status": "SUCCESS", "evidence": [_p("G", _text(300), "Article 9", 9)], "related_passages": []}
    res = eng._retrieve_balanced_subqueries(base, ["s1", "s2"], ["d1", "d2"], sub_ids=["Q1", "Q2"],
                                            per_sub_k=2, total=4)
    ids = [e["passage_id"] for e in res["evidence"]]
    assert ids == ["X1", "B", "Y1", "G"]
    y1 = res["evidence"][2]
    assert y1["correlated_from"] == "X1" and y1["matched_sub_ids"] == ["Q1"]
    assert res["multi_event"]["coverage"]["Q1"] == ["X1", "Y1"]


def test_correlated_node_never_exceeds_the_budget():
    x1 = _p("X1", f"Heavy list. 5. a) {CLAUSE_HI} See also Article Y - list.", "Article X", 10)
    eng = _GraphRRE({"s1": [x1], "s2": [_p("B", _text(100), "Article 2", 2)]})
    base = {"status": "SUCCESS", "evidence": [], "related_passages": []}
    res = eng._retrieve_balanced_subqueries(base, ["s1", "s2"], ["d1", "d2"], sub_ids=["Q1", "Q2"],
                                            per_sub_k=1, total=2)
    assert [e["passage_id"] for e in res["evidence"]] == ["X1", "B"]


def test_correlation_components_contain_no_hardcoded_sor_rules():
    import inspect
    import re
    forbidden = [r"SOR-2026-08-P\d+", r"\bArt(?:icle|\.|iculo)\s*\d+", r"\bpage\s*==\s*\d+",
                 r"\b(?:ippon|waza-ari|yuko|shido|hansoku-make|osaekomi|toketa|matte|mate|kansetsu|shime)\b"]
    for fn in (R.ReasoningRetrievalEngine._correlated_nodes, R.ReasoningRetrievalEngine._article_passages):
        src = inspect.getsource(fn)
        for pat in forbidden:
            assert not re.search(pat, src, re.IGNORECASE), (pat, fn.__qualname__)
