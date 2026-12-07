"""M10c - Forma de la consulta (query_shape), sintesis por escenarios y verificacion V4 de marcas [AUX-n]
(offline: modelo y verificador simulados, 0 tokens de API)."""
import json
import os
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [ROOT, os.path.join(ROOT, "src"), os.path.join(ROOT, "tests")]
for _k in ("GEMINI_API_KEY", "GEMINI_API_KEY_FREE", "GEMINI_API_KEY_PAID", "GOOGLE_API_KEY", "GROQ_API_KEY"):
    os.environ[_k] = ""

import ada_assistant as A  # noqa: E402
import answer_verification as V  # noqa: E402
import decision_integrity as D  # noqa: E402
import query_decomposition as Q  # noqa: E402

PA = "SOR-2026-08-P010-S001"
PB = "SOR-2026-08-P020-S002"
TEXT_A = ("Article 7 Osaekomi Time\na) Ippon:  20 seconds.\nb) Waza-ari: 10 seconds or more, but less than 20 seconds.\n"
          "The referee announces Osaekomi when the hold is established.")
TEXT_B = "The competition area must be at least 14 m x 14 m. Spectators must remain outside the safety area."
PASSAGES = [{"passage_id": PA, "page": 10, "pdf_page_index": 10, "text_original": TEXT_A},
            {"passage_id": PB, "page": 20, "pdf_page_index": 20, "text_original": TEXT_B}]
QA = "The referee announces Osaekomi when the hold is established."
GUIDE = "EXPLANATORY_GUIDE::P0012"
GUIDE_TEXT = ("The referee should announce osaekomi as soon as the control of the opponent lying on the back is clear, "
              "without waiting for the athletes to settle.")
GUIDE_QUOTE = "announce osaekomi as soon as the control of the opponent lying on the back is clear"
RULES = "DISCIPLINARY_CODE::P0003"
SUPPORT = [{"passage_id": GUIDE, "aux_ref": "AUX-1", "authority_level": 2, "doc_id": "EXPLANATORY_GUIDE",
            "text_original": GUIDE_TEXT},
           {"passage_id": RULES, "aux_ref": "AUX-2", "authority_level": 3, "doc_id": "DISCIPLINARY_CODE",
            "text_original": "Sanctions of the disciplinary commission apply to officials and coaches."}]
QUERY = "¿Cómo diferenciar el control de frente del control de espaldas?"
SHAPE = Q.query_shape(QUERY)


@pytest.fixture(scope="module")
def gate():
    return D.DecisionIntegrityGate(PASSAGES)


def stub_verifier(capture=None, unsupported_marker=None):
    """Verificador fijo: todas las citas pertinentes; rechaza las frases con 'unsupported_marker'."""
    def call(prompt):
        if capture is not None:
            capture.append(prompt)
        sents = prompt.split("ANSWER SENTENCES:")[1].strip().split("\n")
        n_q = prompt.split("QUOTES:")[1].split("EXCEPTIONS:")[0].count("\n[")
        return json.dumps({"quotes": [{"n": i, "pertinent": True} for i in range(1, n_q + 1)], "exceptions": [],
                           "answers_question": True,
                           "sentences": [{"n": i, "supported": not (unsupported_marker and unsupported_marker in s),
                                          "unsupported": "x"} for i, s in enumerate(sents, 1)]}), {}, "stub"
    return call


def answer(summary, scenarios=None, doctrine=((GUIDE_QUOTE, "AUX-1"),), quotes=((PA, QA),), citations=(PA,),
           extended="No aplica"):
    obj = {"summary": summary, "normative_basis": f"Art. 7 [{PA}]", "conditions_and_exceptions": "No aplica",
           "extended_analysis": extended, "limitations": "Ninguna", "answerability": "RESPALDADA",
           "citations": list(citations), "evidence_conflicts": [],
           "evidence_quotes": [{"passage_id": p, "quote": q, "supports": "x"} for p, q in quotes],
           "doctrine_quotes": [{"aux_ref": ref, "quote": q, "supports": "x"} for q, ref in doctrine]}
    if scenarios is not None:
        obj["scenarios"] = scenarios
    return json.dumps(obj, ensure_ascii=False)


def run(gate, ans, shape=None, llm_call=None):
    return V.verify(ans, QUERY, "front control versus back control", PASSAGES[:1], PASSAGES[1:], gate,
                    llm_call=llm_call or stub_verifier(), support_passages=SUPPORT, query_shape=shape)


# ------------------------------------------------------------------------------------------------ query_shape
@pytest.mark.parametrize("query,shape,branches", [
    ("¿Cómo diferenciar un waza-ari de un yuko?", "CONTRAST", ["un waza-ari", "un yuko"]),
    ("¿Qué diferencia hay entre un contrato y un convenio?", "CONTRAST", ["un contrato", "un convenio"]),
    ("Compara el plan anual con el plan mensual.", "CONTRAST", ["el plan anual", "el plan mensual"]),
    ("Morning shift vs night shift?", "CONTRAST", ["Morning shift", "night shift"]),
    ("Tell me whether the form is signed or unsigned.", "CONTRAST", ["the form is signed", "unsigned"]),
    ("¿Es válido o nulo?", "CONTRAST", ["válido", "nulo"]),
    ("¿Cuándo se detiene el reloj y cuándo sigue corriendo?", "CONDITIONAL",
     ["se detiene el reloj", "sigue corriendo"]),
    ("¿Qué pasa si llueve y si hace viento?", "CONDITIONAL", ["llueve", "hace viento"]),
    ("If the door is open, enter; otherwise wait.", "CONDITIONAL", ["the door is open", "not (the door is open)"]),
    ("Si el pago llega a tiempo, se confirma; si no, ¿qué ocurre?", "CONDITIONAL",
     ["el pago llega a tiempo", "no (el pago llega a tiempo)"]),
])
def test_query_shape_detects_universal_connectors(query, shape, branches):
    out = Q.query_shape(query)
    assert out["type"] == shape and out["branches"] == branches and out["connector"]


@pytest.mark.parametrize("query", [
    "¿Cuántos shido llevan a hansoku-make?", "¿Se permite la defensa con la cabeza?",
    "¿Qué ocurre si Uke aterriza sobre el cuerpo de Tori?", "¿Se puede o no se puede?", "", "How long is a contest?",
])
def test_simple_queries_keep_the_simple_shape(query):
    assert Q.query_shape(query) == {"type": "SIMPLE", "branches": [], "connector": ""}


def test_query_shape_has_no_domain_vocabulary():
    import inspect
    src = inspect.getsource(Q.query_shape) + json.dumps([p.pattern for _s, _c, p in Q._SHAPE_PATTERNS])
    for term in ("waza", "ippon", "shido", "judo", "osaekomi", "hansoku", "tatami"):
        assert term not in src.lower()


# ------------------------------------------------------------------------------------------ prompt y contrato ADA
def test_scenarios_prompt_names_every_branch_and_the_no_regulation_statement():
    rule = A.scenarios_prompt(SHAPE)
    assert rule.startswith("18. Análisis por Escenarios") and "CONTRAST" in rule
    for branch in SHAPE["branches"]:
        assert f"«{branch}»" in rule
    assert V.NO_EXPRESS_REGULATION["es"] in rule and "NEUTRAL" in rule
    assert A.NO_EXPRESS_REGULATION is V.NO_EXPRESS_REGULATION     # una sola definicion


def test_analysis_schema_requires_scenarios_and_keeps_doctrine_quotes():
    base = A._ANALYSIS_RESPONSE_SCHEMA
    assert A.analysis_schema("prompt sin claves extra", True) is True
    schema = A.analysis_schema(A.DOCTRINE_QUOTES_KEY_TEXT + A.SCENARIOS_KEY_TEXT, True)
    assert {"doctrine_quotes", "scenarios"} <= set(schema["properties"])
    assert "scenarios" in schema["required"] and "doctrine_quotes" not in schema["required"]
    assert schema["propertyOrdering"].index("doctrine_quotes") == schema["propertyOrdering"].index("evidence_quotes") + 1
    assert "scenarios" not in base["properties"]                     # el esquema del proveedor no se modifica
    item = schema["properties"]["scenarios"]["items"]
    assert item["required"] == ["label", "condition", "verdict", "citations"]


def test_auxiliary_context_marks_blocks_in_delivery_order_with_their_role():
    res = {"status": "OK", "parent_child": {"auxiliary": [
        {"chunk_id": RULES, "doc_id": "DISCIPLINARY_CODE", "authority_level": 3, "text": "Texto del reglamento.",
         "role": "REGLAMENTO_COMPLEMENTARIO"},
        {"chunk_id": GUIDE, "doc_id": "EXPLANATORY_GUIDE", "authority_level": 2, "text": GUIDE_TEXT}]}}
    items = A.auxiliary_context(res)
    assert [(a["aux_ref"], a["passage_id"], a["role"]) for a in items] == [
        ("AUX-1", GUIDE, "DOCTRINA_INTERPRETATIVA"), ("AUX-2", RULES, "REGLAMENTO_COMPLEMENTARIO")]
    block = A.auxiliary_prompt_block(items)
    assert block.index("[AUX-1] DOCTRINA_INTERPRETATIVA") < block.index("[AUX-2] REGLAMENTO_COMPLEMENTARIO")
    assert '"aux_ref"' in A.DOCTRINE_QUOTES_KEY_TEXT


# --------------------------------------------------------------------------------------------- V4: marcas AUX
def test_aux_mark_with_literal_quote_is_kept_and_resolved_by_aux_ref(gate):
    out, rec = run(gate, answer(f"Se anuncia al establecerse el control [{PA}], sin esperar [AUX-1]."))
    obj, ver = json.loads(out), rec["verification"]
    assert rec["decision"] == "PERMITIR" and "[AUX-1]" in obj["summary"]
    assert ver["doctrine_quotes"][0]["passage_id"] == GUIDE and ver["doctrine_quotes"][0]["aux_ref"] == "AUX-1"


def test_aux_mark_without_literal_quote_is_pruned_like_an_sor_id(gate):
    summary = (f"Se anuncia al establecerse el control [{PA}] [AUX-2]. "
               "El comité disciplinario interviene siempre [AUX-2].")
    out, rec = run(gate, answer(summary, extended="Solo lo dice la guía [AUX-1].",
                                doctrine=(("texto que no aparece en ningun bloque auxiliar", "AUX-1"),)))
    obj, removed = json.loads(out), rec["verification"]["removed"]
    assert "AUX-2" not in obj["summary"] and PA in obj["summary"]         # la frase con SOR se queda sin la marca
    assert "comité disciplinario" not in obj["summary"]                 # la frase que solo citaba AUX-2 se retira
    assert "AUX-1" not in json.dumps(obj, ensure_ascii=False).replace('"aux_ref"', "")
    assert any("marca sin cita literal valida" in r["reason"] for r in removed)
    assert {r["reason"] for r in rec["verification"]["doctrine_quotes_removed"]} == {"no_literal"}


def test_citations_only_admit_sor_identifiers(gate):
    out, _rec = run(gate, answer(f"Se anuncia al establecerse el control [{PA}] [AUX-1].", citations=(PA, "AUX-1")))
    assert json.loads(out)["citations"] == [PA]


def test_verifier_judges_each_sentence_against_the_sources_it_cites(gate):
    prompts = []
    run(gate, answer(f"Se anuncia al establecerse el control [{PA}]. Sin esperar a que se asienten [AUX-1]."),
        llm_call=stub_verifier(prompts))
    p = prompts[0]
    assert V.SOURCE_NOTE in p and f"<<{GUIDE}>> AUX-1 OFFICIAL IJF GUIDE" in p
    assert f"(cites: {PA})" in p and "(cites: AUX-1)" in p


# ------------------------------------------------------------------------------------------- V4: escenarios
def _scen(label, verdict, citations):
    return {"label": label, "condition": label, "verdict": verdict, "citations": citations}


def test_unsupported_branch_declares_no_express_regulation(gate):
    a, b = SHAPE["branches"]
    scenarios = [_scen(a, f"Se anuncia al establecerse el control [{PA}].", [PA]),
                 _scen(b, "Para este caso se aplica un criterio propio.", [])]
    out, rec = run(gate, answer(f"Depende: {a} y {b} [{PA}].", scenarios), shape=SHAPE)
    obj = json.loads(out)
    assert rec["decision"] == "PERMITIR"
    sa, sb = obj["scenarios"]
    assert sa["status"] == "RESPALDADO" and sa["citations"] == [PA]
    assert sb["status"] == "SIN_REGULACION_EXPRESA" and sb["citations"] == []
    assert sb["verdict"] == V.NO_EXPRESS_REGULATION["es"] and sb["label"] == b        # la rama no se omite
    assert rec["verification"]["scenario_coverage"][1]["status"] == "SIN_REGULACION_EXPRESA"


def test_scenario_citing_an_unquoted_passage_is_not_supported(gate):
    a, b = SHAPE["branches"]
    scenarios = [_scen(a, f"Se anuncia al establecerse el control [{PA}].", [PA]),
                 _scen(b, f"El área mide al menos 14 m x 14 m [{PB}].", [PB])]
    out, _rec = run(gate, answer(f"Depende: {a} y {b} [{PA}].", scenarios), shape=SHAPE)
    sb = json.loads(out)["scenarios"][1]
    assert sb["status"] == "SIN_REGULACION_EXPRESA" and PB not in json.dumps(sb)


def test_aux_supported_scenario_counts_as_support(gate):
    a, b = SHAPE["branches"]
    scenarios = [_scen(a, f"Se anuncia al establecerse el control [{PA}].", [PA]),
                 _scen(b, "Se anuncia sin esperar a que se asienten [AUX-1].", ["AUX-1"])]
    out, _rec = run(gate, answer(f"Depende: {a} y {b} [{PA}].", scenarios), shape=SHAPE)
    sb = json.loads(out)["scenarios"][1]
    assert sb["status"] == "RESPALDADO" and sb["citations"] == ["AUX-1"]


def test_branch_without_scenario_is_added(gate):
    a, b = SHAPE["branches"]
    out, rec = run(gate, answer(f"Depende: {a} y {b} [{PA}].",
                                [_scen(a, f"Se anuncia al establecerse el control [{PA}].", [PA])]), shape=SHAPE)
    added = json.loads(out)["scenarios"][-1]
    assert added["label"] == b and added.get("added") is True and added["verdict"] == V.NO_EXPRESS_REGULATION["es"]
    assert rec["verification"]["scenario_coverage"][-1]["added"] is True


def test_summary_cannot_affirm_a_single_branch(gate):
    a, b = SHAPE["branches"]
    scenarios = [_scen(a, f"Se anuncia al establecerse el control [{PA}].", [PA]),
                 _scen(b, "Sin respaldo.", [])]
    out, rec = run(gate, answer(f"Con {a} se anuncia osaekomi [{PA}]. El reloj corre [{PA}].", scenarios),
                   shape=SHAPE)
    summary = json.loads(out)["summary"]
    assert summary.startswith("La respuesta depende del supuesto:") and f"«{a}»" in summary and f"«{b}»" in summary
    assert f"Con {a}" not in summary and "El reloj corre" in summary
    assert rec["verification"]["summary_neutral_lead"] is True
    assert any(r.get("layer") == "coherencia" for r in rec["verification"]["removed"])


def test_neutral_summary_is_left_untouched(gate):
    a, b = SHAPE["branches"]
    scenarios = [_scen(a, f"Se anuncia al establecerse el control [{PA}].", [PA]), _scen(b, "Sin respaldo.", [])]
    summary = f"Hay que distinguir el {a} y el {b} [{PA}]."
    out, rec = run(gate, answer(summary, scenarios), shape=SHAPE)
    assert json.loads(out)["summary"] == summary and rec["verification"]["summary_neutral_lead"] is False


def test_sor_remains_mandatory_even_with_aux_supported_scenarios(gate):
    a, b = SHAPE["branches"]
    scenarios = [_scen(a, "Se anuncia sin esperar [AUX-1].", ["AUX-1"]), _scen(b, "Sin respaldo.", [])]
    out, rec = run(gate, answer(f"Depende de {a} y de {b} [AUX-1].", scenarios, quotes=(), citations=()),
                   shape=SHAPE)
    assert rec["decision"] == "ABSTENER" and "sin_cita_pertinente" in rec["failed_checks"]


def test_simple_shape_ignores_scenarios(gate):
    out, rec = run(gate, answer(f"Se anuncia al establecerse el control [{PA}].",
                                [_scen("x", "y", [])]), shape={"type": "SIMPLE", "branches": []})
    assert "scenario_coverage" not in rec["verification"]
    assert json.loads(out)["scenarios"] == [_scen("x", "y", [])]


# ------------------------------------------------------------------------- DIG-06 / DIG-10 con AUX y escenarios
# Caso en vivo «apoyar vs. clavarse» (M10): DIG-06 no contaba como respaldo las cifras de la Guia citadas en
# 'doctrine_quotes' y leia como cifra la marca AUX-n o la etiqueta «Escenario n».
GUIDE_NUM = "EXPLANATORY_GUIDE::P0040"
GUIDE_NUM_TEXT = ("When the landing is doubtful the referee may consult the video and must decide within 5 seconds "
                  "of the stop.")
GUIDE_NUM_QUOTE = "the referee may consult the video and must decide within 5 seconds of the stop"
SUPPORT_NUM = [{"passage_id": GUIDE_NUM, "aux_ref": "AUX-1", "authority_level": 2, "doc_id": "EXPLANATORY_GUIDE",
                "text_original": GUIDE_NUM_TEXT}]
NUM_SUMMARY = f"El árbitro anuncia osaekomi [{PA}] y, si la caída es dudosa, decide en 5 segundos [AUX-1]."


def _check(res, code):
    return next(c for c in res["checks"] if c["code"] == code)


def test_numbers_ignore_aux_marks_and_scenario_labels():
    assert D.numbers_in("Escenario 1: waza-ari [AUX-1]; Scenario 2 (AUX-2), rama 3 y AUX-12: 10 segundos") == {"10"}


def test_dig06_accepts_a_figure_backed_by_a_literal_doctrine_quote(gate):
    ans = answer(NUM_SUMMARY, doctrine=((GUIDE_NUM_QUOTE, "AUX-1"),))
    by_arg = gate.evaluate(ans, QUERY, "", PASSAGES[:1], PASSAGES[1:], support_passages=SUPPORT_NUM)
    in_related = gate.evaluate(ans, QUERY, "", PASSAGES[:1], [*PASSAGES[1:], *SUPPORT_NUM])   # entrega de V4
    without = gate.evaluate(ans, QUERY, "", PASSAGES[:1], PASSAGES[1:])
    assert _check(by_arg, "DIG-06_CIFRAS_RESPALDADAS")["passed"]
    assert _check(in_related, "DIG-06_CIFRAS_RESPALDADAS")["passed"]
    assert not _check(without, "DIG-06_CIFRAS_RESPALDADAS")["passed"]


def test_dig06_ignores_a_doctrine_quote_that_is_not_literal(gate):
    ans = answer(NUM_SUMMARY, doctrine=(("the referee must always decide within 5 seconds of any stop", "AUX-1"),))
    res = gate.evaluate(ans, QUERY, "", PASSAGES[:1], PASSAGES[1:], support_passages=SUPPORT_NUM)
    assert not _check(res, "DIG-06_CIFRAS_RESPALDADAS")["passed"]


def test_dig06_checks_scenario_figures_but_not_their_labels(gate, monkeypatch):
    monkeypatch.setattr(D, "FIX_ALL_VISIBLE_FIELDS", True)
    ok = [_scen("Escenario 1", "Se decide en 5 segundos [AUX-1].", [PA, "AUX-1"]),
          _scen("Escenario 2", f"Se anuncia osaekomi [{PA}].", [PA])]
    bad = [_scen("Escenario 1", "Se decide en 7 segundos [AUX-1].", [PA, "AUX-1"])]
    doctrine = ((GUIDE_NUM_QUOTE, "AUX-1"),)
    res_ok = gate.evaluate(answer(NUM_SUMMARY, ok, doctrine=doctrine), QUERY, "", PASSAGES[:1], PASSAGES[1:],
                           support_passages=SUPPORT_NUM)
    res_bad = gate.evaluate(answer(NUM_SUMMARY, bad, doctrine=doctrine), QUERY, "", PASSAGES[:1], PASSAGES[1:],
                            support_passages=SUPPORT_NUM)
    assert _check(res_ok, "DIG-06_CIFRAS_RESPALDADAS")["passed"]
    assert "7" in _check(res_bad, "DIG-06_CIFRAS_RESPALDADAS")["detail"]


def test_dig02_does_not_abstain_for_a_scenario_citing_an_unquoted_passage(gate, monkeypatch):
    """La rama que cita un pasaje sin cita literal la deja sin respaldo V4; el DIG no abstiene toda la respuesta."""
    monkeypatch.setattr(D, "FIX_ALL_VISIBLE_FIELDS", True)
    scen = [_scen("Escenario 1", f"Se aplica el área de competición [{PB}].", [PB])]
    res = gate.evaluate(answer(NUM_SUMMARY, scen, doctrine=((GUIDE_NUM_QUOTE, "AUX-1"),)), QUERY, "",
                        PASSAGES[:1], PASSAGES[1:], support_passages=SUPPORT_NUM)
    assert _check(res, "DIG-02_CITAS_CON_CITA_LITERAL")["passed"]


def test_scenarios_with_aux_marks_and_guide_figures_pass_dig06_and_dig10(gate, monkeypatch):
    monkeypatch.setattr(D, "FIX_ALL_VISIBLE_FIELDS", True)
    scen = [_scen("Escenario 1", "Si la caída es dudosa, se decide en 5 segundos [AUX-1].", [PA, "AUX-1"]),
            _scen("Escenario 2", f"Si el control es claro, se anuncia osaekomi [{PA}].", [PA])]
    res = gate.evaluate(answer(NUM_SUMMARY, scen, doctrine=((GUIDE_NUM_QUOTE, "AUX-1"),)), QUERY, "",
                        PASSAGES[:1], PASSAGES[1:], support_passages=SUPPORT_NUM)
    for code in ("DIG-02_CITAS_CON_CITA_LITERAL", "DIG-06_CIFRAS_RESPALDADAS", "DIG-10_REFERENCIAS_ENTREGADAS"):
        assert _check(res, code)["passed"], _check(res, code)


def test_ada_passes_the_auxiliary_context_to_the_integrity_gate():
    import inspect
    src = inspect.getsource(A.ArbitrationDecisionAssistant._analyze_situation_core)
    assert "support_passages=aux_items" in src.split("def _dig_eval")[1].split("completion_info")[0]


# ------------------------------------------------------------- caso en vivo M10+M11: DIG-05/06/07 («apoyar vs. clavarse»)
# Traza (usage_metrics): V4 inactivo (decidio el DIG clasico) y search_query_en truncado a la primera linea de la
# consulta con vinetas («...into the tatami:»): sin las preguntas, DIG-05/07 no encontraban la consulta en ingles.
GUIDE_TERM = "EXPLANATORY_GUIDE::P0050"
GUIDE_TERM_TEXT = ("When the scores are equal at the end of golden score the referees decide by hantei with the "
                   "flags raised at the same time.")
GUIDE_TERM_QUOTE = "the referees decide by hantei with the flags raised at the same time"
SUPPORT_TERM = [{"passage_id": GUIDE_TERM, "aux_ref": "AUX-1", "authority_level": 2, "doc_id": "EXPLANATORY_GUIDE",
                 "text_original": GUIDE_TERM_TEXT}]


def test_dig07_accepts_a_term_backed_by_a_literal_doctrine_quote():
    gate = D.DecisionIntegrityGate(PASSAGES)
    gate.distinctive = set(gate.distinctive) | {"hantei"}
    ans = answer(f"Se anuncia osaekomi [{PA}] y, en empate, se decide por hantei [AUX-1].",
                 doctrine=((GUIDE_TERM_QUOTE, "AUX-1"),))
    with_aux = gate.evaluate(ans, QUERY, "", PASSAGES[:1], PASSAGES[1:], support_passages=SUPPORT_TERM)
    without = gate.evaluate(ans, QUERY, "", PASSAGES[:1], PASSAGES[1:])
    assert _check(with_aux, "DIG-07_TERMINOS_RESPALDADOS")["passed"]
    assert "hantei" in _check(without, "DIG-07_TERMINOS_RESPALDADOS")["detail"]


def test_dig07_ignores_a_term_from_a_doctrine_quote_that_is_not_literal():
    gate = D.DecisionIntegrityGate(PASSAGES)
    gate.distinctive = set(gate.distinctive) | {"hantei"}
    ans = answer(f"Se anuncia osaekomi [{PA}] y se decide por hantei [AUX-1].",
                 doctrine=(("the referees always decide by hantei in every single case", "AUX-1"),))
    res = gate.evaluate(ans, QUERY, "", PASSAGES[:1], PASSAGES[1:], support_passages=SUPPORT_TERM)
    assert not _check(res, "DIG-07_TERMINOS_RESPALDADOS")["passed"]


LIVE_BULLETS = ("Tori proyecta a uke de espalda, pero cae apoyando primero la cabeza, diferenciar apoyar de clavarse"
                "\n\n• ¿Vale la puntuación?\n• ¿Qué sanción corresponde por la acción de cabeza?\n"
                "• ¿Puede seguir en el torneo?")


def test_bulleted_query_is_translated_whole_not_only_its_first_line():
    """La traduccion se queda con la primera linea de la salida: la consulta va en una sola linea, de modo que
    search_query_en (que DIG-05 y DIG-07 usan como consulta) conserva las tres preguntas."""
    ada = A.ArbitrationDecisionAssistant.__new__(A.ArbitrationDecisionAssistant)
    ada._last_translation_usage = {}

    def echo_translation(prompt):   # "traduce" devolviendo el texto recibido, linea a linea como un modelo real
        return prompt.split("Query to translate: ", 1)[1].rsplit("\nEnglish translation:", 1)[0], {}
    ada._call_llm = echo_translation
    d = ada._bullet_decomposition(LIVE_BULLETS, 7)
    for question in ("¿Vale la puntuación?", "¿Qué sanción corresponde", "¿Puede seguir en el torneo?"):
        assert question in d["search_query_en"]
    assert [s["technical_en"].split(". ")[-1] for s in d["sub_queries"]] == [
        "¿Vale la puntuación?", "¿Qué sanción corresponde por la acción de cabeza?", "¿Puede seguir en el torneo?"]


def test_dig05_is_not_relaxed_by_auxiliary_context():
    """DIG-05 (pertinencia de las citas SOR) es invariante del proyecto (CLAUDE.md): el contexto auxiliar no lo
    satisface. Una respuesta que solo cita la Guia sigue sin cita SOR pertinente."""
    gate = D.DecisionIntegrityGate(PASSAGES)
    ans = answer(f"Se decide en 5 segundos [AUX-1].", doctrine=((GUIDE_NUM_QUOTE, "AUX-1"),), quotes=(), citations=())
    res = gate.evaluate(ans, QUERY, "", PASSAGES[:1], PASSAGES[1:], support_passages=SUPPORT_NUM)
    assert not _check(res, "DIG-05_PERTINENCIA_MINIMA")["passed"]


# --------------------------------------------- prueba en vivo 2: DIG clasico en local (flags de compose ausentes)
def test_sor_quote_misplaced_in_doctrine_quotes_counts_for_dig02_and_is_validated():
    gate = D.DecisionIntegrityGate(PASSAGES)
    good = json.loads(answer(f"Se anuncia osaekomi [{PA}].", quotes=()))
    good["doctrine_quotes"] = [{"passage_id": PA, "quote": QA, "supports": "x"}]
    res = gate.evaluate(json.dumps(good), QUERY, "", PASSAGES[:1], PASSAGES[1:])
    assert _check(res, "DIG-02_CITAS_CON_CITA_LITERAL")["passed"] and _check(res, "DIG-03_CITA_LITERAL")["passed"]
    bad = dict(good, doctrine_quotes=[{"passage_id": PA, "quote": "the referee invents a rule that is not written",
                                       "supports": "x"}])
    res_bad = gate.evaluate(json.dumps(bad), QUERY, "", PASSAGES[:1], PASSAGES[1:])
    assert not _check(res_bad, "DIG-03_CITA_LITERAL")["passed"]


def _production_flags_loader():
    import ast
    src = open(os.path.join(ROOT, "app.py"), encoding="utf-8").read()
    node = next(n for n in ast.parse(src).body if isinstance(n, ast.FunctionDef) and n.name == "_apply_production_flags")
    scope = {"os": os, "re": __import__("re"), "__file__": os.path.join(ROOT, "app.py")}
    exec(compile(ast.Module(body=[node], type_ignores=[]), "app.py", "exec"), scope)
    return scope["_apply_production_flags"], src


def test_local_run_applies_the_production_flags_of_docker_compose(tmp_path, monkeypatch):
    loader, src = _production_flags_loader()
    compose = tmp_path / "docker-compose.yml"
    compose.write_text('    environment:\n      ADA_VERIFICATION_V4: "1"   # V4\n      ADA_UNIFIED_ANSWER: "1"\n'
                       '      GROQ_MODEL: "${GROQ_MODEL:-openai/gpt-oss-120b}"\n      KEEP_ME: "0"\n', encoding="utf-8")
    for k in ("ADA_VERIFICATION_V4", "ADA_UNIFIED_ANSWER", "GROQ_MODEL"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("KEEP_ME", "1")                       # .env / entorno real: prioridad
    applied = loader(str(compose))
    assert os.environ["ADA_VERIFICATION_V4"] == "1" and os.environ["ADA_UNIFIED_ANSWER"] == "1"
    assert os.environ["GROQ_MODEL"] == "openai/gpt-oss-120b" and os.environ["KEEP_ME"] == "1"
    assert "KEEP_ME" not in applied
    # se aplica antes de importar los modulos que leen los flags al cargarse
    assert src.index("    _apply_production_flags()") < src.index("from rag_engine import RagEngine")


def test_real_compose_declares_what_v4_and_bullets_need(monkeypatch):
    loader, _src = _production_flags_loader()
    names = ("ADA_VERIFICATION_V4", "ADA_UNIFIED_ANSWER", "ADA_QUERY_DECOMPOSITION", "ADA_TARGETED_REASSEMBLY",
             "ADA_SEMANTIC_CACHE", "LLM_JSON_SCHEMA")
    for k in names:
        monkeypatch.delenv(k, raising=False)
    applied = loader(os.path.join(ROOT, "docker-compose.yml"))
    assert all(applied.get(k) == "1" for k in names), applied
    assert not any("KEY" in k for k in applied)               # las claves de API solo van en .env


def test_translation_keeps_every_line_of_a_bulleted_query():
    ada = A.ArbitrationDecisionAssistant.__new__(A.ArbitrationDecisionAssistant)
    seen = []

    def model(prompt):   # el modelo devuelve una linea por vineta
        seen.append(prompt.split("Query to translate: ", 1)[1].split("\n", 1)[0])
        return ("Tori throws uke onto the back but uke lands head first\n• Is the score valid?\n"
                "• Which penalty applies to the head action?\n• Can the athlete continue in the tournament?"), {}
    ada._call_llm = model
    out = ada._translate_to_technical_english(LIVE_BULLETS)
    assert "\n" not in seen[0] and seen[0].count("•") == 3
    for q in ("Is the score valid?", "Which penalty applies", "continue in the tournament"):
        assert q in out
