"""M1 - descomposicion previa de la consulta en subconsultas atomicas (sin red: modelo y urlopen simulados)."""

from __future__ import annotations

import inspect
import io
import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
for _p in (ROOT, ROOT / "src"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

import llm_provider as L  # noqa: E402
import query_decomposition as QD  # noqa: E402

QUERY = ("Durante el combate un atleta cae de lado tras un ataque y el otro sigue en ne-waza. "
         "¿Debe continuar el combate? ¿Debe el árbitro dar mate? ¿Hay puntuación?")


def _sub(i, es, en, kind="explicit", dep=""):
    return {"id": f"Q{i}", "kind": kind, "depends_on": dep, "source_span": es if kind == "explicit" else "",
            "question_es": es, "technical_en": en}


def _payload(subs, search_en="Should the contest continue, should the referee call matte and is there a score?"):
    return json.dumps({"sub_queries": subs, "is_compound": len(subs) > 1, "search_query_en": search_en})


GOOD = [
    _sub(1, "¿Debe continuar el combate cuando un atleta cae de lado y el otro sigue en ne-waza?",
         "Should the contest continue when an athlete lands on the side and the opponent continues in ne-waza?"),
    _sub(2, "¿Debe el árbitro anunciar mate cuando un atleta cae de lado y el otro sigue en ne-waza?",
         "Should the referee announce matte when an athlete lands on the side and the opponent continues in ne-waza?"),
    _sub(3, "¿Hay puntuación cuando un atleta cae de lado tras un ataque?",
         "Is a score awarded when an athlete lands on the side after an attack?"),
]


# ---------------------------------------------------------------------------
# Esquema por llamada en llm_provider
# ---------------------------------------------------------------------------

class _Resp(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def _capture(monkeypatch):
    seen = {}
    body = {"candidates": [{"finishReason": "STOP", "content": {"parts": [{"text": "{}"}]}}], "usageMetadata": {}}

    def _fake_urlopen(req, timeout=None):
        seen["payload"] = json.loads(req.data.decode("utf-8"))
        return _Resp(json.dumps(body).encode("utf-8"))

    monkeypatch.setattr(L.urllib.request, "urlopen", _fake_urlopen)
    return seen


def test_gemini_uses_call_specific_schema_and_keeps_analysis_schema_by_default(monkeypatch):
    seen = _capture(monkeypatch)
    client = L.GeminiClient(api_key="k-test", model="gemini-flash-lite-latest")
    client.generate("p", json_mode=True, json_schema=L.QUERY_DECOMPOSITION_SCHEMA)
    assert seen["payload"]["generationConfig"]["responseSchema"] == L.QUERY_DECOMPOSITION_SCHEMA
    client.generate("p", json_mode=True, json_schema=True)
    assert seen["payload"]["generationConfig"]["responseSchema"] == L.ANALYSIS_RESPONSE_SCHEMA


def test_generate_with_fallback_forwards_the_schema(monkeypatch):
    seen = _capture(monkeypatch)
    mgr = L.MultiProviderLLMManager(gemini_api_key="k-test", groq_api_key=None)
    text, meta = mgr.generate_with_fallback("p", json_mode=True, json_schema=L.QUERY_DECOMPOSITION_SCHEMA)
    assert text == "{}"
    assert seen["payload"]["generationConfig"]["responseSchema"] == L.QUERY_DECOMPOSITION_SCHEMA
    schema = L.QUERY_DECOMPOSITION_SCHEMA
    assert schema["required"] == ["sub_queries", "is_compound", "search_query_en"]
    assert schema["properties"]["sub_queries"]["items"]["required"] == ["id", "kind", "question_es", "technical_en"]


# ---------------------------------------------------------------------------
# Prompt y codigo sin casos concretos
# ---------------------------------------------------------------------------

SPECIFIC_TERMS = ("ippon", "waza-ari", "yuko", "shido", "hansoku", "osaekomi", "matte", "sentado", "golden score",
                  "seoi", "cadet", "veteran")


def test_prompt_and_module_contain_no_cases_or_vocabulary_mappings():
    prompt = QD.build_prompt("<consulta>", 6).lower()
    source = inspect.getsource(QD).lower()
    for term in SPECIFIC_TERMS:
        assert term not in prompt, term
        assert term not in source, term
    assert "->" not in prompt                      # sin tabla de equivalencias de vocabulario
    assert prompt.count("<consulta>") == 1 and prompt.rstrip().endswith("<<<<consulta>>>>")


def test_prompt_respects_configured_limit(monkeypatch):
    monkeypatch.setenv("ADA_DECOMP_MAX_SUBQUERIES", "3")
    assert QD.max_subqueries() == 3 and "At most 3 sub-questions" in QD.build_prompt("q")
    monkeypatch.setenv("ADA_DECOMP_MAX_SUBQUERIES", "99")
    assert QD.max_subqueries() == 8
    monkeypatch.setenv("ADA_DECOMP_MAX_SUBQUERIES", "x")
    assert QD.max_subqueries() == QD.DEFAULT_MAX_SUBQUERIES


# ---------------------------------------------------------------------------
# Validacion
# ---------------------------------------------------------------------------

def test_valid_compound_decomposition_is_kept():
    d = QD.parse_and_validate(_payload(GOOD), QUERY)
    assert d["source"] == "llm" and d["is_compound"] is True
    assert [s["id"] for s in d["sub_queries"]] == ["Q1", "Q2", "Q3"]
    assert d["dropped"] == []


def test_technical_quantities_are_allowed_but_invented_locators_are_not():
    subs = [
        _sub(1, "¿Cuenta si cae a 90 grados?", "Does a landing at 90 degrees count?"),
        _sub(2, "¿Cuánto dura la inmovilización?", "How long is the hold, 20 seconds?"),
        _sub(3, "¿A qué distancia está la zona?", "Is the safety area 2 meters wide?"),
        _sub(4, "¿Qué dice el artículo 15?", "What does Article 15.2 say about it?"),
        _sub(5, "¿Qué dice la página?", "What does page 168 say?"),
        _sub(6, "¿Qué pasaje aplica?", "Which passage applies, SOR-2026-08-P168-S188?"),
    ]
    d = QD.parse_and_validate(_payload(subs), "Un atleta cae, ¿cuenta? ¿cuánto dura? ¿qué zona?")
    assert [s["id"] for s in d["sub_queries"]] == ["Q1", "Q2", "Q3"]
    assert {x["id"] for x in d["dropped"]} == {"Q4", "Q5", "Q6"}
    assert all(x["reason"].startswith("localizador_inventado") for x in d["dropped"])


def test_locators_written_by_the_user_are_allowed():
    subs = [_sub(1, "¿Qué dice el artículo 15?", "What does Article 15 say?"),
            _sub(2, "¿Y la página 9?", "And page 9?")]
    d = QD.parse_and_validate(_payload(subs, "What do article 15 and page 9 say?"),
                              "¿Qué dice el artículo 15? ¿Y la pág. 9?")
    assert len(d["sub_queries"]) == 2 and not d["dropped"]


def test_invented_locator_in_search_query_invalidates_the_decomposition():
    assert QD.parse_and_validate(_payload(GOOD, "What does Article 15 say?"), QUERY) is None


def test_duplicates_incomplete_and_orphan_implicit_are_dropped():
    subs = [
        GOOD[0],
        dict(GOOD[0], id="Q2"),                                            # mismo texto
        _sub(3, "", "Missing Spanish"),                                    # incompleta
        _sub(4, "¿Previa?", "Prerequisite?", kind="implicit", dep="Q9"),   # dependencia inexistente
        _sub(5, "¿Condición previa?", "Prior condition?", kind="implicit", dep="Q1"),
        dict(GOOD[2], id="Q1"),                                            # id repetido
    ]
    d = QD.parse_and_validate(_payload(subs), QUERY)
    assert [s["id"] for s in d["sub_queries"]] == ["Q1", "Q5"]
    reasons = {x["id"]: x["reason"] for x in d["dropped"]}
    assert reasons["Q2"] == "duplicada" and reasons["Q3"] == "campos_incompletos"
    assert reasons["Q4"] == "implicita_sin_dependencia_valida" and reasons["Q1"] == "id_duplicado"


def test_cap_keeps_explicit_first():
    subs = [_sub(i, f"¿Pregunta número {w}?", f"Question {w}?") for i, w in
            enumerate(["uno", "dos", "tres"], 1)]
    subs.insert(1, _sub(9, "¿Requisito?", "Requirement?", kind="implicit", dep="Q1"))
    d = QD.parse_and_validate(_payload(subs), "q", max_n=3)
    assert [s["id"] for s in d["sub_queries"]] == ["Q1", "Q2", "Q3"]
    assert {"id": "Q9", "reason": "tope_subconsultas"} in d["dropped"]


@pytest.mark.parametrize("raw", ["no json", "[1,2]", json.dumps({"sub_queries": GOOD}), None])
def test_invalid_output_returns_none(raw):
    assert QD.parse_and_validate(raw, QUERY) is None


def test_simple_query_or_empty_list_yields_one_subquery():
    d = QD.parse_and_validate(_payload([]), "¿Cuánto dura el combate?")
    assert d["is_compound"] is False and len(d["sub_queries"]) == 1
    assert d["sub_queries"][0]["technical_en"] == d["search_query_en"]


# ---------------------------------------------------------------------------
# Respaldo estructural (sin modelo)
# ---------------------------------------------------------------------------

def test_structural_fallback_splits_each_question_and_keeps_context():
    d = QD.structural_fallback(QUERY, "english query")
    assert d["source"] == "structural" and d["is_compound"] is True
    assert [s["source_span"] for s in d["sub_queries"]] == [
        "¿Debe continuar el combate?", "¿Debe el árbitro dar mate?", "¿Hay puntuación?"]
    assert all("cae de lado" in s["question_es"] for s in d["sub_queries"])
    rre_q, dom_q = QD.retrieval_lists(d)
    assert rre_q == dom_q == [s["question_es"] for s in d["sub_queries"]]


def test_structural_fallback_single_question_and_cap():
    d = QD.structural_fallback("¿Cuánto dura el combate?", "How long is the contest?")
    assert d["is_compound"] is False and d["sub_queries"][0]["technical_en"] == "How long is the contest?"
    many = " ".join(f"¿pregunta {w}?" for w in ["alfa", "beta", "gamma", "delta"])
    assert len(QD.structural_fallback(many, "x", max_n=3)["sub_queries"]) == 3


# ---------------------------------------------------------------------------
# Integracion en ADA (modelo simulado; recuperacion real)
# ---------------------------------------------------------------------------

@pytest.fixture(scope="module")
def engine():
    from rag_engine import RagEngine
    llm_mgr = L.MultiProviderLLMManager(gemini_api_key=None, groq_api_key=None)
    return RagEngine(str(ROOT), llm_manager=llm_mgr)


def _wire(ada, monkeypatch, decomposition_reply):
    calls = {"decomp": 0, "translate": 0, "multi": []}

    def _fake_decomp(prompt):
        calls["decomp"] += 1
        return decomposition_reply

    def _fake_llm(prompt):
        if "Query to translate:" in prompt:
            calls["translate"] += 1
            return "translated english query", {}
        return json.dumps({"summary": "test", "answerability": "EVIDENCIA_INSUFICIENTE"}), {"successful_provider": "Mock"}

    orig_multi = ada.rre.retrieve_multi_event

    def _spy_multi(*args, **kwargs):
        calls["multi"].append(kwargs)
        return orig_multi(*args, **kwargs)

    monkeypatch.setattr(ada, "_call_decomposition_llm", _fake_decomp)
    monkeypatch.setattr(ada, "_call_llm", _fake_llm)
    monkeypatch.setattr(ada.rre, "retrieve_multi_event", _spy_multi)
    return calls


def test_ada_uses_llm_subqueries_for_retrieval_without_translation_call(engine, monkeypatch):
    monkeypatch.setenv("ADA_QUERY_DECOMPOSITION", "1")
    ada = engine.ada
    calls = _wire(ada, monkeypatch, (_payload(GOOD), {"successful_model": "mock-lite",
                                                      "token_usage": {"prompt_tokens": 7, "completion_tokens": 3,
                                                                      "total_tokens": 10}}))
    res = ada.analyze_situation(QUERY, top_k=5)
    assert calls["decomp"] == 1 and calls["translate"] == 0
    assert calls["multi"] and calls["multi"][0]["sub_queries"] == [s["technical_en"] for s in GOOD]
    assert calls["multi"][0]["sub_domain_queries"] == [s["question_es"] for s in GOOD]
    qd = res["query_decomposition"]
    assert qd["source"] == "llm" and qd["model"] == "mock-lite" and len(qd["sub_queries"]) == 3
    assert (res.get("multi_event") or {}).get("enabled") is True
    assert res["llm_meta"]["search_query_en"] == json.loads(_payload(GOOD))["search_query_en"]


def test_ada_provider_failure_uses_local_projection_and_question_split(engine, monkeypatch):
    monkeypatch.setenv("ADA_QUERY_DECOMPOSITION", "1")
    ada = engine.ada
    calls = _wire(ada, monkeypatch, (None, {"errors": {"Gemini": {"error_type": "TEMPORARY"}}}))
    res = ada.analyze_situation(QUERY, top_k=5)
    assert calls["decomp"] == 1 and calls["translate"] == 0     # sin segunda espera al proveedor caido
    qd = res["query_decomposition"]
    assert qd["source"] == "structural" and qd["fallback_reason"] == "proveedor_no_disponible"
    assert len(qd["sub_queries"]) == 3
    assert calls["multi"] and len(calls["multi"][0]["sub_queries"]) == 3


def test_ada_invalid_output_falls_back_to_regular_translation(engine, monkeypatch):
    monkeypatch.setenv("ADA_QUERY_DECOMPOSITION", "1")
    ada = engine.ada
    calls = _wire(ada, monkeypatch, ("not json", {}))
    res = ada.analyze_situation(QUERY, top_k=5)
    assert calls["decomp"] == 1 and calls["translate"] == 1
    assert res["query_decomposition"]["fallback_reason"] == "salida_no_valida"
    assert res["llm_meta"]["search_query_en"] == "translated english query"


def test_ada_flag_off_keeps_previous_flow(engine, monkeypatch):
    monkeypatch.delenv("ADA_QUERY_DECOMPOSITION", raising=False)
    ada = engine.ada
    calls = _wire(ada, monkeypatch, (_payload(GOOD), {}))
    res = ada.analyze_situation("¿Cuánto dura un combate de seniors?", top_k=5)
    assert calls["decomp"] == 0 and calls["translate"] == 1
    assert "query_decomposition" not in res


def test_decomposition_is_computed_once_per_query(engine, monkeypatch):
    monkeypatch.setenv("ADA_QUERY_DECOMPOSITION", "1")
    ada = engine.ada
    calls = _wire(ada, monkeypatch, (_payload(GOOD), {}))
    state = {}
    ada._analyze_situation_core(QUERY, top_k=5, decomposition_state=state)
    ada._analyze_situation_core(QUERY, top_k=5, decomposition_state=state)   # re-ensamblado
    assert calls["decomp"] == 1 and state["value"]["source"] == "llm"


def test_decision_dimensions_rule_is_generic():
    """Regla 12: control del combate y gradacion de la consecuencia, sin tecnicas, sanciones ni articulos."""
    import re
    prompt = QD.build_prompt("<consulta>", 6)
    rule = prompt.split("12. Decision dimensions:", 1)[1].split("Output ONLY", 1)[0].lower()
    assert "referee's control of the contest" in rule and "graduation of the consequence" in rule
    assert "implicit sub-question" in rule
    for pat in (r"\bmate\b", r"\bkansetsu", r"\bshime", r"\bshido\b", r"\bhansoku", r"\bart(?:icle|\.)\s*\d",
                r"\bpage\s*\d", r"sor-2026"):
        assert not re.search(pat, rule), pat


def test_html_entities_from_the_model_are_decoded():
    subs = [_sub(1, "&iquest;Est&aacute; permitido el agarre?", "Is the grip &amp; hold allowed?"),
            _sub(2, "&iquest;Qu&eacute; consecuencia tiene?", "What is the consequence?")]
    d = QD.parse_and_validate(_payload(subs, "Is the grip &amp; hold allowed and what is the consequence?"),
                              "¿Está permitido el agarre? ¿Qué consecuencia tiene?")
    q1, q2 = d["sub_queries"]
    assert q1["question_es"] == "¿Está permitido el agarre?" and q1["source_span"] == "¿Está permitido el agarre?"
    assert q1["technical_en"] == "Is the grip & hold allowed?" and q2["question_es"] == "¿Qué consecuencia tiene?"
    assert d["search_query_en"] == "Is the grip & hold allowed and what is the consequence?"
