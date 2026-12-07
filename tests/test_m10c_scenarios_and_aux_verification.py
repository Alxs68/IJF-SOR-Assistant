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
