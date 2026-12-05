"""M3 - sintesis por subconsultas ('sub_answers') y verificacion V4 por subconsulta (sin red: modelo y verificador
simulados). Una subconsulta sin respaldo queda SIN_RESPALDO y las demas se responden; nunca se abstiene toda la
consulta por falta de respaldo de una parte. DIG-04/DIG-08 siguen siendo controles duros."""
import inspect
import json
import os
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [ROOT, os.path.join(ROOT, "src"), os.path.join(ROOT, "tests")]
for _k in ("GEMINI_API_KEY", "GOOGLE_API_KEY", "GROQ_API_KEY"):
    os.environ[_k] = ""

import answer_verification as V  # noqa: E402
import decision_integrity as D  # noqa: E402
import llm_provider as L  # noqa: E402
import ada_assistant as A  # noqa: E402

PA = "SOR-2026-08-P010-S001"
PB = "SOR-2026-08-P020-S002"
TEXT_A = ("Article 7 Osaekomi Time\na) Ippon:  20 seconds.\nb) Waza-ari: 10 seconds or more, but less than 20 seconds.\n"
          "The referee announces Osaekomi when the hold is established.")
TEXT_B = "The competition area must be at least 14 m x 14 m. Spectators must remain outside the safety area."
PASSAGES = [{"passage_id": PA, "page": 10, "pdf_page_index": 10, "text_original": TEXT_A},
            {"passage_id": PB, "page": 20, "pdf_page_index": 20, "text_original": TEXT_B}]
QA = "The referee announces Osaekomi when the hold is established."
QB = "The competition area must be at least 14 m x 14 m."
SUBS = [{"id": "Q1", "question_es": "¿Cuándo se anuncia osaekomi?"},
        {"id": "Q2", "question_es": "¿Qué tamaño mínimo tiene el área?"},
        {"id": "Q3", "question_es": "¿Qué color debe tener la silla del árbitro?"}]
QUERY = "¿Cuándo se anuncia osaekomi? ¿Qué tamaño mínimo tiene el área? ¿De qué color es la silla del árbitro?"


@pytest.fixture(scope="module")
def gate():
    return D.DecisionIntegrityGate(PASSAGES)


def answer(sub_answers, summary=None, answerability="RESPALDADA", quotes=((PA, QA), (PB, QB))):
    return json.dumps({
        "summary": summary if summary is not None else f"Se anuncia al establecerse el control [{PA}] y el área mide al menos 14 m x 14 m [{PB}].",
        "normative_basis": f"Art. 7 [{PA}]", "conditions_and_exceptions": "No aplica", "extended_analysis": "No aplica",
        "limitations": "Ninguna", "answerability": answerability, "citations": [], "evidence_conflicts": [],
        "evidence_quotes": [{"passage_id": p, "quote": q, "supports": "x"} for p, q in quotes],
        "sub_answers": sub_answers}, ensure_ascii=False)


GOOD = [
    {"id": "Q1", "verdict": "SI", "answer": f"Se anuncia cuando el control queda establecido [{PA}]."},
    {"id": "Q2", "verdict": "SI", "answer": f"El área mide como mínimo 14 m x 14 m [{PB}]."},
    {"id": "Q3", "verdict": "SIN_RESPALDO", "answer": "Los pasajes entregados no contienen el color de la silla."},
]


def verdict(unsupported_marker=None, answers=True):
    """Verificador fijo: rechaza las frases que contienen 'unsupported_marker'; el resto, respaldadas."""
    def call(prompt):
        sents = prompt.split("ANSWER SENTENCES:")[1].strip().split("\n")
        n_q = prompt.split("QUOTES:")[1].split("EXCEPTIONS:")[0].count("\n[")
        obj = {"quotes": [{"n": i, "pertinent": True} for i in range(1, n_q + 1)], "exceptions": [],
               "answers_question": answers,
               "sentences": [{"n": i, "supported": not (unsupported_marker and unsupported_marker in s),
                              "unsupported": "x"} for i, s in enumerate(sents, 1)]}
        return json.dumps(obj), {"prompt_tokens": 10, "completion_tokens": 5}, "stub-verifier"
    return call


def run(gate, ans, llm_call=None, subs=SUBS):
    return V.verify(ans, QUERY, "When is osaekomi announced? Minimum area size? Referee chair colour?",
                    PASSAGES[:1], PASSAGES[1:], gate, llm_call=llm_call, sub_queries=subs)


def subs_of(out):
    return {s["id"]: s for s in json.loads(out)["sub_answers"]}


# ---------------------------------------------------------------------------
# Contrato y esquema
# ---------------------------------------------------------------------------

def test_schema_requires_sub_answers_only_in_its_own_variant():
    assert "sub_answers" not in L.ANALYSIS_RESPONSE_SCHEMA["properties"]
    s = L.ANALYSIS_SUB_ANSWERS_SCHEMA
    assert "sub_answers" in s["required"] and s["propertyOrdering"].index("sub_answers") < s["propertyOrdering"].index("summary")
    item = s["properties"]["sub_answers"]["items"]
    assert item["required"] == ["id", "verdict", "answer"]
    assert item["properties"]["verdict"]["enum"] == ["SI", "NO", "CONDICIONAL", "SIN_RESPALDO"]


def test_contract_requires_one_valid_entry_per_subquery():
    ids = ["Q1", "Q2", "Q3"]
    assert A.contract_problems(answer(GOOD), ids) == []
    assert A.contract_problems(answer(GOOD)) == []                       # sin subconsultas no se exige nada
    assert "falta_sub_answer:Q3" in A.contract_problems(answer(GOOD[:2]), ids)
    bad = [dict(GOOD[0], verdict="QUIZAS"), GOOD[1], GOOD[1], {"id": "Q9", "verdict": "SI", "answer": "x"},
           {"id": "Q3", "verdict": "NO", "answer": " "}]
    probs = A.contract_problems(answer(bad), ids)
    assert {"sub_answer_veredicto:Q1", "sub_answer_duplicada:Q2", "sub_answer_desconocida:Q9",
            "sub_answer_vacia:Q3"} <= set(probs)
    no_list = json.loads(answer(GOOD))
    no_list.pop("sub_answers")
    assert "falta:sub_answers" in A.contract_problems(json.dumps(no_list), ids)


def test_prompt_block_lists_every_subquery_and_is_parsed_back():
    block = A.sub_answers_prompt(SUBS)
    assert A.expected_sub_ids("x\n" + block + "y") == ["Q1", "Q2", "Q3"]
    for s in SUBS:
        assert f"- {s['id']}: {s['question_es']}" in block
    assert A.expected_sub_ids("prompt sin subconsultas") == []
    generic = (inspect.getsource(A.sub_answers_prompt) + A.SUB_SUMMARY_TEXT + A.SUB_ANSWERS_KEY_TEXT).lower()
    for term in ("ippon", "waza-ari", "yuko", "shido", "osaekomi", "matte", "art. 1", "page 1"):
        assert term not in generic


def test_analysis_call_uses_sub_answers_schema_and_retries_an_incomplete_answer(monkeypatch):
    monkeypatch.setenv("LLM_JSON_MODE", "1")
    monkeypatch.setenv("LLM_JSON_SCHEMA", "1")
    ada = A.ArbitrationDecisionAssistant.__new__(A.ArbitrationDecisionAssistant)
    seen = []
    replies = [answer(GOOD[:2]), answer(GOOD)]

    def _invoke(prompt, task=None, json_mode=False, json_schema=False, deadline=None):
        assert task == "synthesis"
        seen.append(json_schema)
        return replies[len(seen) - 1], {"successful_provider": "Mock"}

    monkeypatch.setattr(ada, "_invoke_llm", _invoke)
    text, meta = ada._call_analysis_llm('"evidence_quotes"\n' + A.sub_answers_prompt(SUBS) + "Respuesta JSON:")
    assert seen == [L.ANALYSIS_SUB_ANSWERS_SCHEMA, L.ANALYSIS_SUB_ANSWERS_SCHEMA]
    assert meta["json_contract"]["valid"] is True
    assert "falta_sub_answer:Q3" in meta["json_contract"]["attempts"][0]["problems"]
    seen.clear()
    replies[:] = [answer(GOOD)]
    ada._call_analysis_llm('"evidence_quotes"\nRespuesta JSON:')
    assert seen == [True]                                                   # sin subconsultas: esquema anterior


# ---------------------------------------------------------------------------
# Verificador V4 por subconsulta
# ---------------------------------------------------------------------------

def test_all_supported_subqueries_are_answered(gate):
    out, rec = run(gate, answer(GOOD), verdict())
    assert rec["decision"] == "PERMITIR"
    cov = rec["verification"]["subquery_coverage"]
    assert cov["Q1"]["status"] == cov["Q2"]["status"] == "RESPALDADA"
    assert cov["Q1"]["cited_passages"] == [PA] and cov["Q2"]["cited_passages"] == [PB]
    assert cov["Q3"] == {"verdict": "SIN_RESPALDO", "status": "SIN_RESPALDO", "reason": "declarada_por_el_modelo",
                         "cited_passages": [], "removed_sentences": 0}
    obj = json.loads(out)
    assert obj["response_kind"] == "PARCIAL" and obj["answerability"] == "RESPALDADA"
    assert subs_of(out)["Q3"]["answer"] == GOOD[2]["answer"]


def test_unsupported_subanswer_becomes_sin_respaldo_and_the_rest_is_kept(gate):
    subs = [dict(GOOD[0], answer=GOOD[0]["answer"] + " Además requiere bandera azul INVENTADO."), GOOD[1], GOOD[2]]
    subs[0]["answer"] = f"El árbitro levanta la bandera azul INVENTADO [{PA}]."
    out, rec = run(gate, answer(subs), verdict(unsupported_marker="INVENTADO"))
    assert rec["decision"] == "PERMITIR"
    s = subs_of(out)
    assert s["Q1"]["verdict"] == "SIN_RESPALDO" and s["Q1"]["answer"] == V.NO_SUPPORT_TEXT["es"]
    assert s["Q2"]["verdict"] == "SI" and PB in s["Q2"]["answer"]
    cov = rec["verification"]["subquery_coverage"]["Q1"]
    assert cov["reason"] == "sin_frases_respaldadas" and cov["removed_sentences"] == 1
    assert any(r["field"] == "sub_answers.Q1" and r["layer"] == "2" for r in rec["verification"]["removed"])


def test_unsupported_number_in_a_subanswer_is_removed_by_layer_1c(gate):
    subs = [dict(GOOD[0], answer=f"Se necesitan 45 segundos [{PA}]."), GOOD[1], GOOD[2]]
    out, rec = run(gate, answer(subs), verdict())
    assert subs_of(out)["Q1"]["verdict"] == "SIN_RESPALDO"
    assert any(r["field"] == "sub_answers.Q1" and r["layer"] == "1c" for r in rec["verification"]["removed"])
    assert rec["decision"] == "PERMITIR"


def test_omitted_and_uncited_subanswers_are_marked(gate):
    subs = [{"id": "Q1", "verdict": "SI", "answer": "Se anuncia cuando el control queda establecido."}, GOOD[1]]
    out, rec = run(gate, answer(subs), verdict())
    cov = rec["verification"]["subquery_coverage"]
    assert cov["Q1"]["reason"] == "sin_cita_pertinente" and cov["Q3"]["reason"] == "omitida"
    assert [s["id"] for s in json.loads(out)["sub_answers"]] == ["Q1", "Q2", "Q3"]
    assert rec["decision"] == "PERMITIR"


def test_emptied_summary_is_rebuilt_from_verified_subanswers(gate):
    out, rec = run(gate, answer(GOOD, summary="Resumen INVENTADO sin respaldo."), verdict(unsupported_marker="INVENTADO"))
    obj = json.loads(out)
    assert rec["decision"] == "PERMITIR" and rec["verification"]["summary_rebuilt"] is True
    assert obj["summary"].startswith("(Q1) ") and "(Q2) " in obj["summary"] and "(Q3)" not in obj["summary"]


def test_nothing_supported_is_an_answer_not_an_abstention(gate):
    subs = [{"id": s["id"], "verdict": "SIN_RESPALDO", "answer": "Los pasajes entregados no lo contienen."} for s in SUBS]
    out, rec = run(gate, answer(subs, summary="Resumen INVENTADO.", answerability="EVIDENCIA_INSUFICIENTE"),
                   verdict(unsupported_marker="INVENTADO", answers=False))
    obj = json.loads(out)
    assert rec["decision"] == "PERMITIR" and rec["failed_checks"] == []
    assert obj["response_kind"] == "NO_CUBIERTA" and obj["summary"] == V.ALL_UNSUPPORTED_TEXT["es"]
    assert rec["verification"]["answers_question"] is False


def test_hard_checks_still_abstain_the_whole_answer(gate, monkeypatch):
    checks = [{"code": "DIG-04_CITA_NO_SHADOW", "passed": False}, {"code": "DIG-08_SIN_INFLUENCIA_SHADOW", "passed": True}]
    monkeypatch.setattr(gate, "evaluate", lambda *a, **k: {"decision": "ABSTENER", "failed_checks": [], "checks": checks})
    _out, rec = run(gate, answer(GOOD), verdict())
    assert rec["decision"] == "ABSTENER" and rec["failed_checks"] == ["DIG-04_CITA_NO_SHADOW"]


def test_reduced_mode_keeps_the_full_dig_decision(gate, monkeypatch):
    checks = [{"code": c, "passed": True} for c in V.HARD_CHECKS]
    monkeypatch.setattr(gate, "evaluate", lambda *a, **k: {"decision": "ABSTENER", "failed_checks": ["DIG-05_X"],
                                                         "checks": checks})
    _out, rec = run(gate, answer(GOOD), llm_call=None)
    assert rec["verification"]["mode"] == "REDUCIDA" and rec["decision"] == "ABSTENER"
    assert "subquery_coverage" in rec["verification"]


def test_without_subqueries_the_previous_behaviour_is_unchanged(gate):
    out, rec = run(gate, answer(GOOD, summary="Resumen INVENTADO sin respaldo."), verdict(unsupported_marker="INVENTADO"),
                   subs=None)
    assert rec["decision"] == "ABSTENER" and "sin_respuesta_respaldada" in rec["failed_checks"]
    assert "subquery_coverage" not in rec["verification"] and "response_kind" not in json.loads(out)


# ---------------------------------------------------------------------------
# Extremo a extremo (RRE real; descomposicion, generador y verificador simulados)
# ---------------------------------------------------------------------------

@pytest.fixture(scope="module")
def ada():
    from llm_provider import MultiProviderLLMManager
    from rag_engine import RagEngine
    return RagEngine(ROOT, llm_manager=MultiProviderLLMManager(gemini_api_key=None, groq_api_key=None)).ada


E2E_SUBS = [("¿Cuánto dura un combate de la categoría senior?", "What is the duration of a senior contest?"),
            ("¿Cuándo se anuncia osaekomi?", "When is osaekomi announced?")]


def test_e2e_sub_answers_reach_the_structured_answer(ada, monkeypatch):
    from _ada_contract_helpers import StubLLM, grounded_answer
    monkeypatch.setenv("ADA_QUERY_DECOMPOSITION", "1")
    monkeypatch.setenv("ADA_VERIFICATION_V4", "1")
    monkeypatch.setattr(D, "FIX_ALL_VISIBLE_FIELDS", True)
    decomp = {"sub_queries": [{"id": f"Q{i + 1}", "kind": "explicit", "depends_on": "", "source_span": es,
                               "question_es": es, "technical_en": en} for i, (es, en) in enumerate(E2E_SUBS)],
              "is_compound": True, "search_query_en": " ".join(en for _, en in E2E_SUBS)}
    monkeypatch.setattr(ada, "_call_decomposition_llm", lambda p: (json.dumps(decomp), {}))
    prompts = []

    def analysis(prompt, delivered):
        prompts.append(prompt)
        obj = json.loads(grounded_answer(prompt, delivered[:1]))
        obj["sub_answers"] = [
            {"id": "Q1", "verdict": "SI", "answer": f"Aplica la regla citada [{delivered[0]}]."},
            {"id": "Q2", "verdict": "SIN_RESPALDO", "answer": "Los pasajes entregados no lo contienen."}]
        return json.dumps(obj, ensure_ascii=False)

    monkeypatch.setattr(ada, "_call_llm", StubLLM(analysis=analysis))
    monkeypatch.setattr(ada, "_call_verifier", verdict())
    res = ada.analyze_situation(" ".join(es for es, _ in E2E_SUBS), top_k=5)
    assert prompts and A.expected_sub_ids(prompts[-1]) == ["Q1", "Q2"] and '"sub_answers"' in prompts[-1]
    if res["status"] != "SUCCESS":
        pytest.skip(f"la respuesta mecanica de prueba no es verificable en este modo: {res.get('mode')}")
    sa = {s["id"]: s for s in res["structured_answer"]["sub_answers"]}
    assert set(sa) == {"Q1", "Q2"} and sa["Q2"]["verdict"] == "SIN_RESPALDO"
    assert set(res["subquery_coverage"]) == {"Q1", "Q2"}
    assert res["structured_answer"]["response_kind"] in ("COMPLETA", "PARCIAL")


def test_e2e_without_v4_the_prompt_has_no_sub_answers(ada, monkeypatch):
    from _ada_contract_helpers import StubLLM, grounded_answer
    monkeypatch.setenv("ADA_QUERY_DECOMPOSITION", "1")
    monkeypatch.delenv("ADA_VERIFICATION_V4", raising=False)
    monkeypatch.setattr(D, "FIX_ALL_VISIBLE_FIELDS", True)
    decomp = {"sub_queries": [{"id": f"Q{i + 1}", "kind": "explicit", "question_es": es, "technical_en": en}
                              for i, (es, en) in enumerate(E2E_SUBS)],
              "is_compound": True, "search_query_en": "x y"}
    monkeypatch.setattr(ada, "_call_decomposition_llm", lambda p: (json.dumps(decomp), {}))
    prompts = []
    monkeypatch.setattr(ada, "_call_llm", StubLLM(analysis=lambda p, d: (prompts.append(p), grounded_answer(p, d[:1]))[1]))
    res = ada.analyze_situation(" ".join(es for es, _ in E2E_SUBS), top_k=5)
    assert prompts and A.expected_sub_ids(prompts[-1]) == [] and '"sub_answers"' not in prompts[-1]
    assert "sub_answers" not in (res.get("structured_answer") or {})


# ---------------------------------------------------------------------------
# M5: el desglose no es mas estricto que el resumen verificado que se muestra a la vez
# ---------------------------------------------------------------------------

def _mapped(map_a=("Q1",), map_b=("Q2",)):
    return [dict(PASSAGES[0], matched_sub_ids=list(map_a)), dict(PASSAGES[1], matched_sub_ids=list(map_b))]


SUMMARY_2 = f"Se anuncia al establecerse el control [{PA}]. El área mide al menos 14 m x 14 m [{PB}]."
BAD_Q1 = [dict(GOOD[0], answer=f"El árbitro levanta la bandera azul INVENTADO [{PA}]."), GOOD[1], GOOD[2]]


def run_mapped(gate, ans, llm_call, passages):
    return V.verify(ans, QUERY, "When is osaekomi announced? Minimum area size? Referee chair colour?",
                    passages[:1], passages[1:], gate, llm_call=llm_call, sub_queries=SUBS)


def test_m5_subanswer_removed_but_supported_by_the_summary_is_aligned(gate):
    out, rec = run_mapped(gate, answer(BAD_Q1, summary=SUMMARY_2), verdict(unsupported_marker="INVENTADO"), _mapped())
    s, cov = subs_of(out), rec["verification"]["subquery_coverage"]
    assert s["Q1"]["verdict"] == "SI" and s["Q1"]["answer"] == f"Se anuncia al establecerse el control [{PA}]."
    assert cov["Q1"]["status"] == "RESPALDADA" and cov["Q1"]["reason"] is None
    assert cov["Q1"]["source"] == "resumen_verificado" and cov["Q1"]["cited_passages"] == [PA]
    assert cov["Q1"]["removed_sentences"] == 1                          # la retirada queda registrada
    assert "source" not in cov["Q2"] and json.loads(out)["response_kind"] == "PARCIAL"   # Q3 declarada SIN_RESPALDO


def test_m5_no_alignment_when_the_summary_sentence_is_also_unsupported(gate):
    summ = f"Se anuncia con bandera azul INVENTADO [{PA}]. El área mide al menos 14 m x 14 m [{PB}]."
    out, rec = run_mapped(gate, answer(BAD_Q1, summary=summ), verdict(unsupported_marker="INVENTADO"), _mapped())
    assert subs_of(out)["Q1"]["verdict"] == "SIN_RESPALDO"
    assert rec["verification"]["subquery_coverage"]["Q1"]["reason"] == "sin_frases_respaldadas"


def test_m5_no_alignment_with_a_passage_retrieved_for_another_subquery(gate):
    out, rec = run_mapped(gate, answer(BAD_Q1, summary=SUMMARY_2), verdict(unsupported_marker="INVENTADO"),
                          _mapped(map_a=("Q2",)))
    assert subs_of(out)["Q1"]["verdict"] == "SIN_RESPALDO"
    assert "source" not in rec["verification"]["subquery_coverage"]["Q1"]


def test_m5_declared_and_omitted_subanswers_are_never_aligned(gate):
    subs = [GOOD[1], dict(GOOD[2])]                                      # Q1 omitida, Q3 declarada SIN_RESPALDO
    summ = SUMMARY_2 + f" Otra frase sobre la silla [{PA}]."
    out, rec = run_mapped(gate, answer(subs, summary=summ), verdict(), _mapped(map_a=("Q1", "Q3")))
    cov = rec["verification"]["subquery_coverage"]
    assert cov["Q1"]["reason"] == "omitida" and cov["Q3"]["reason"] == "declarada_por_el_modelo"
    assert subs_of(out)["Q1"]["verdict"] == subs_of(out)["Q3"]["verdict"] == "SIN_RESPALDO"


def test_m5_without_retrieval_mapping_behaviour_is_unchanged(gate):
    out, rec = run(gate, answer(BAD_Q1, summary=SUMMARY_2), verdict(unsupported_marker="INVENTADO"))
    assert subs_of(out)["Q1"]["verdict"] == "SIN_RESPALDO"


# ---------------------------------------------------------------------------
# H5: conectores colgantes tras la poda y coherencia del resumen con el desglose
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("text,expected", [
    ("A continuación, solo debe permitir la transición.", "Solo debe permitir la transición."),
    ("Sin embargo, se da mate.", "Se da mate."),
    ("However, the referee calls mate.", "The referee calls mate."),
    ("El árbitro decide lo siguiente:", "El árbitro decide lo siguiente."),
    ("Después del mate se reanuda.", "Después del mate se reanuda."),     # sin coma: no es un conector de enlace
    ("Se da mate.", "Se da mate."),
])
def test_strip_dangling_connectors(text, expected):
    assert V._strip_dangling(text) == expected


def test_dangling_connector_is_removed_when_the_previous_sentence_was_pruned(gate):
    summ = f"Primera frase INVENTADO [{PA}]. A continuación, se anuncia al establecerse el control [{PA}]."
    out, rec = run(gate, answer(GOOD, summary=summ), verdict(unsupported_marker="INVENTADO"))
    assert json.loads(out)["summary"].startswith("Se anuncia al establecerse")
    assert "summary" in rec["verification"]["connectors_stripped"]


def test_connector_is_kept_when_nothing_was_pruned(gate):
    summ = f"Sin embargo, se anuncia al establecerse el control [{PA}]. El área mide al menos 14 m x 14 m [{PB}]."
    out, rec = run(gate, answer(GOOD[:2], summary=summ, quotes=((PA, QA), (PB, QB))),
                   verdict(), subs=SUBS[:2])
    assert json.loads(out)["summary"].startswith("Sin embargo,")
    assert "connectors_stripped" not in rec["verification"]


SUBS_2 = SUBS[:2]


def test_summary_sentence_contradicting_a_no_verdict_is_removed(gate):
    subs = [{"id": "Q1", "verdict": "NO", "answer": f"No se anuncia antes de establecerse el control [{PA}]."},
            GOOD[1]]
    summ = f"Sí, se permite anunciarlo en cualquier momento [{PA}]. El área mide al menos 14 m x 14 m [{PB}]."
    out, rec = run_mapped_subs(gate, answer(subs, summary=summ), verdict(), _mapped(), SUBS_2)
    obj = json.loads(out)
    assert "cualquier momento" not in obj["summary"] and "14 m x 14 m" in obj["summary"]
    assert any(r["layer"] == "coherencia" and "NO de Q1" in r["reason"] for r in rec["verification"]["removed"])
    assert rec["decision"] == "PERMITIR"


def test_negated_summary_sentence_is_coherent_with_a_no_verdict(gate):
    subs = [{"id": "Q1", "verdict": "NO", "answer": f"No se anuncia antes de establecerse el control [{PA}]."},
            GOOD[1]]
    summ = f"No se permite anunciarlo antes del control [{PA}]. El área mide al menos 14 m x 14 m [{PB}]."
    out, rec = run_mapped_subs(gate, answer(subs, summary=summ), verdict(), _mapped(), SUBS_2)
    assert "No se permite" in json.loads(out)["summary"]
    assert not any(r["layer"] == "coherencia" for r in rec["verification"]["removed"])


def test_summary_sentence_about_a_declared_unsupported_subquery_is_removed(gate):
    subs = [GOOD[0], {"id": "Q2", "verdict": "SIN_RESPALDO", "answer": "Los pasajes no lo contienen."}]
    out, rec = run_mapped_subs(gate, answer(subs, summary=SUMMARY_2), verdict(), _mapped(), SUBS_2)
    obj = json.loads(out)
    assert "14 m x 14 m" not in obj["summary"] and obj["summary"].startswith("Se anuncia")
    assert obj["summary"].endswith(V.PARTIAL_SCOPE_TEXT["es"])          # declara el alcance verificado
    assert rec["verification"]["summary_scope_note"] == ["Q2"] and obj["response_kind"] == "PARCIAL"


def test_complete_answer_has_no_scope_note(gate):
    subs = [GOOD[0], GOOD[1]]
    out, rec = run_mapped_subs(gate, answer(subs, summary=SUMMARY_2), verdict(), _mapped(), SUBS_2)
    assert V.PARTIAL_SCOPE_TEXT["es"] not in json.loads(out)["summary"]
    assert "summary_scope_note" not in rec["verification"]


def run_mapped_subs(gate, ans, llm_call, passages, subs):
    return V.verify(ans, QUERY, "When is osaekomi announced? Minimum area size?",
                    passages[:1], passages[1:], gate, llm_call=llm_call, sub_queries=subs)
