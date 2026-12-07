"""M9c - razonamiento arbitral multifuente (100 % offline: sin red ni APIs; el LLM se sustituye por dobles).

Cubre:
  - limpieza de puntuacion residual tras reparar citas (K3: ",,." -> ".", "regido por y." -> "regido.");
  - respaldo de nivel 2-3 en V4: la Guia Explicativa (nivel 2) se acepta como respaldo literal no decisorio y no
    genera falsas abstenciones por huella SHADOW (DIG-08); el SOR sigue siendo obligatorio;
  - consumo en ADA del contexto auxiliar Padre-Hijo (jerarquia 1/2/3) y directrices de sintesis arbitral
    (ventaja unilateral / secuencia viciada, integridad del sistema de puntuacion - validacion N1 del PO).
"""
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
import ada_assistant as A  # noqa: E402

PA = "SOR-2026-08-P176-S192"
TEXT_A = ("Article 18.1 Shido (Slight Infringements Group)\n"
          "c) If an athlete (blue) commits a slight infringement and his opponent (white with NO waza-ari) throws him "
          "for waza-ari, white will be given waza-ari and blue will be penalised with shido.\n"
          "Two shido will be given as warnings and the third will be hansoku-make.")
SOR = [{"passage_id": PA, "page": 176, "pdf_page_index": 176, "text_original": TEXT_A}]
GUIDE_ID = "EXPLANATORY_GUIDE::P0040"
GUIDE_TEXT = ("Unilateral advantage. Letting the action continue after a slight infringement protects only the attack "
              "of the non-offending athlete. When the non-offending athlete does not score, the offender cannot obtain "
              "a valid score from that sequence: the referee announces Mate and penalises the offender.")
GUIDE = {"passage_id": GUIDE_ID, "doc_id": "EXPLANATORY_GUIDE", "authority_level": 2, "text_original": GUIDE_TEXT}
QUERY = "Blue commits a slight infringement and white throws him for waza-ari: what is given?"
SOR_QUOTE = ("c) If an athlete (blue) commits a slight infringement and his opponent (white with NO waza-ari) "
             "throws him for waza-ari, white will be given waza-ari and blue will be penalised with shido.")
GUIDE_QUOTE = "Letting the action continue after a slight infringement protects only the attack of the non-offending athlete."


@pytest.fixture(scope="module")
def gate():
    return D.DecisionIntegrityGate(SOR)


def answer(summary, quotes=((PA, SOR_QUOTE),), doctrine=(), **extra):
    obj = {"summary": summary, "normative_basis": f"Art. 18.1 [{PA}]", "conditions_and_exceptions": "No aplica",
           "extended_analysis": "No aplica", "limitations": "Ninguna", "answerability": "RESPALDADA",
           "citations": [PA], "evidence_conflicts": [],
           "evidence_quotes": [{"passage_id": p, "quote": q} for p, q in quotes]}
    if doctrine:
        obj["doctrine_quotes"] = [{"chunk_id": p, "quote": q, "supports": "ventaja"} for p, q in doctrine]
    obj.update(extra)
    return json.dumps(obj, ensure_ascii=False)


def all_supported(prompts=None):
    """Verificador LLM fijo: todas las frases respaldadas y todas las citas pertinentes."""
    def call(prompt):
        if prompts is not None:
            prompts.append(prompt)
        n_s = prompt.split("ANSWER SENTENCES:")[1].count("\n[") + 1
        n_q = prompt.split("QUOTES:")[1].split("EXCEPTIONS:")[0].count("\n[")
        return json.dumps({"quotes": [{"n": i, "pertinent": True} for i in range(1, n_q + 1)],
                           "sentences": [{"n": i, "supported": True} for i in range(1, n_s + 1)],
                           "exceptions": [], "answers_question": True}), {}, "stub-verifier"
    return call


def verify(gate, ans, support=(), supplementary=(), prompts=None):
    return V.verify(ans, QUERY, QUERY, SOR, [], gate, llm_call=all_supported(prompts),
                    supplementary_texts=supplementary, support_passages=support)


# ---------------------------------------------------------------- puntuacion residual (K3)
def test_k3_residue_after_citation_link_is_cleaned():
    raw = ("Dicha infracción no afecta el marcador [SOR-2026-08-P089-S104]"
           "(https://example.org/IJF_SOR.pdf#page=89),,.")
    assert V.tidy_punctuation(raw).endswith("#page=89).")


@pytest.mark.parametrize("raw,clean", [
    ("sin alterar el marcador reglamentario regido por y.", "sin alterar el marcador reglamentario regido."),
    ("Texto [SOR-2026-08-P010-S001], ; .", "Texto [SOR-2026-08-P010-S001]."),
    ("uno,, dos", "uno, dos"),
    ("Se aplica conforme a y.", "Se aplica."),
    ("governed by and.", "governed."),
])
def test_dangling_signs_and_connectors_are_removed(raw, clean):
    assert V.tidy_punctuation(raw) == clean


@pytest.mark.parametrize("text", [
    "Ver Art. 18.1 y 18.2. Fin.",
    "Distancia de 1,5 m. Tiempo 10:30.",
    "Según el SOR, ... la acción continúa.",
    "entre el atleta A y el atleta B.",
    "https://example.org/a.pdf#page=12 es la fuente.",
])
def test_tidy_leaves_legitimate_punctuation_untouched(text):
    assert V.tidy_punctuation(text) == text


def test_verify_tidies_visible_fields_and_records_it(gate):
    out, rec = verify(gate, answer(f"Se otorga waza-ari y shido al infractor [{PA}],,."))
    obj = json.loads(out)
    assert rec["decision"] == "PERMITIR"
    assert obj["summary"].endswith(f"[{PA}].")
    assert "summary" in rec["verification"]["punctuation_tidied"]


# ---------------------------------------------------------------- Guia Explicativa (nivel 2) como respaldo valido
_ADV_SUMMARY = (f"White receives waza-ari and blue is penalised with shido [{PA}]. The unilateral advantage protects only "
                "the attack of the non-offending athlete.")


def test_guide_support_prevents_false_shadow_abstention(gate):
    # El mismo texto llega tambien como SHADOW (unidad derivada de la Guia): sin el respaldo de nivel 2, sus palabras
    # cuentan como huella SHADOW (DIG-08) y la respuesta se abstiene.
    ans = answer(_ADV_SUMMARY, doctrine=((GUIDE_ID, GUIDE_QUOTE),))
    _out, rec_without = verify(gate, ans, supplementary=[GUIDE_TEXT])
    assert rec_without["decision"] == "ABSTENER"
    assert "DIG-08_SIN_INFLUENCIA_SHADOW" in rec_without["failed_checks"]
    out, rec = verify(gate, ans, support=[GUIDE], supplementary=[GUIDE_TEXT])
    assert rec["decision"] == "PERMITIR", rec
    dq = json.loads(out)["doctrine_quotes"]
    assert [(q["passage_id"], q["authority_level"]) for q in dq] == [(GUIDE_ID, 2)]
    assert rec["verification"]["doctrine_quotes"] == dq


def test_verifier_receives_quoted_guide_passage_with_authority_header(gate):
    prompts = []
    verify(gate, answer(_ADV_SUMMARY, doctrine=((GUIDE_ID, GUIDE_QUOTE),)), support=[GUIDE], prompts=prompts)
    assert f"<<{GUIDE_ID}>> OFFICIAL IJF GUIDE (authority level 2)" in prompts[0]
    assert V.SUPPORT_NOTE.strip() in prompts[0]


def test_non_literal_guide_quote_is_dropped_without_abstaining(gate):
    ans = answer(f"White receives waza-ari and blue is penalised with shido [{PA}].",
                 doctrine=((GUIDE_ID, "The referee always gives the advantage to whoever attacks first."),))
    out, rec = verify(gate, ans, support=[GUIDE])
    assert rec["decision"] == "PERMITIR"
    assert json.loads(out)["doctrine_quotes"] == []
    assert rec["verification"]["doctrine_quotes_removed"] == [{"passage_id": GUIDE_ID, "reason": "no_literal"}]


def test_guide_quote_misplaced_in_evidence_quotes_is_moved(gate):
    ans = answer(f"White receives waza-ari and blue is penalised with shido [{PA}].",
                 quotes=((PA, SOR_QUOTE), (GUIDE_ID, GUIDE_QUOTE)))
    out, rec = verify(gate, ans, support=[GUIDE])
    obj = json.loads(out)
    assert rec["decision"] == "PERMITIR"
    assert {q["passage_id"] for q in obj["evidence_quotes"]} == {PA}
    assert [q["passage_id"] for q in obj["doctrine_quotes"]] == [GUIDE_ID]


def test_guide_never_replaces_the_primary_sor(gate):
    ans = answer("The unilateral advantage protects only the attack of the non-offending athlete.", quotes=(),
                 doctrine=((GUIDE_ID, GUIDE_QUOTE),), citations=[], normative_basis="Guía Explicativa IJF")
    _out, rec = verify(gate, ans, support=[GUIDE])
    assert rec["decision"] == "ABSTENER"
    assert "sin_cita_pertinente" in rec["failed_checks"]


def test_support_map_only_accepts_official_levels_2_and_3():
    sm = V.support_map([GUIDE,
                        dict(GUIDE, passage_id="DISCIPLINARY_CODE::P0003", authority_level=3),
                        dict(GUIDE, passage_id="SOR_2026_08_14::P0277", authority_level=1),
                        dict(GUIDE, passage_id=PA, authority_level=2),          # un id SOR nunca es nivel 2-3
                        dict(GUIDE, passage_id="X::P1", authority_level=2, text_original=""),
                        {"chunk_id": "EXPLANATORY_GUIDE::P0099", "authority_level": "2", "text": "texto"}])
    assert set(sm) == {GUIDE_ID, "DISCIPLINARY_CODE::P0003", "EXPLANATORY_GUIDE::P0099"}


def test_without_support_passages_the_contract_is_unchanged(gate):
    out, rec = verify(gate, answer(f"White receives waza-ari and blue is penalised with shido [{PA}]."))
    assert rec["decision"] == "PERMITIR"
    assert "doctrine_quotes" not in json.loads(out)


# ---------------------------------------------------------------- ADA: contexto auxiliar Padre-Hijo (1/2/3)
def _aux(chunk, level, text="Texto auxiliar suficiente.", heading="H"):
    return {"chunk_id": chunk, "doc_id": chunk.split("::")[0], "authority_level": level, "heading": heading,
            "pages": [12], "has_diagram": level == 2, "text": text, "score": 0.5}


def test_auxiliary_context_keeps_levels_2_3_guide_first_and_caps_text():
    res = {"status": "OK", "parent_child": {"auxiliary": [
        _aux("DISCIPLINARY_CODE::P0003", 3), _aux("SOR_2026_08_14::P0277", 1),
        _aux("EXPLANATORY_GUIDE::P0016", 2, text="x" * (A.AUX_MAX_CHARS + 500)), _aux("EXPLANATORY_GUIDE::P0018", 2),
        _aux("ATHLETE_ELIGIBILITY::P0001", 3, text="  ")]}}
    items = A.auxiliary_context(res)
    assert [(a["passage_id"], a["authority_level"]) for a in items] == [
        ("EXPLANATORY_GUIDE::P0016", 2), ("EXPLANATORY_GUIDE::P0018", 2), ("DISCIPLINARY_CODE::P0003", 3)]
    assert len(items[0]["text_original"]) <= A.AUX_MAX_CHARS
    assert A.auxiliary_context({"status": "ABSTAIN", "parent_child": res["parent_child"]}) == []
    assert A.auxiliary_context({"status": "OK"}) == []


def test_auxiliary_prompt_block_labels_authority_and_uses_its_own_separator():
    items = A.auxiliary_context({"status": "OK", "parent_child": {"auxiliary": [
        _aux("EXPLANATORY_GUIDE::P0016", 2, heading="Waza-ari score"), _aux("DISCIPLINARY_CODE::P0003", 3)]}})
    block = A.auxiliary_prompt_block(items)
    # M10c: cada bloque lleva su marca [AUX-n] y su rol; el identificador del padre queda como fuente.
    assert "[AUX-1] DOCTRINA_INTERPRETATIVA" in block and "fuente EXPLANATORY_GUIDE::P0016" in block
    assert "[AUX-2] REGLAMENTO_COMPLEMENTARIO" in block and "DOCTRINA INTERPRETATIVA OFICIAL, nivel 2" in block
    assert "REGLAMENTO COMPLEMENTARIO IJF, nivel 3" in block
    assert "\n\n---\n\n" not in block      # el separador de pasajes SOR mide el prompt compactado de pago


@pytest.mark.parametrize("query,scoring,penalty", [
    ("Si el azul comete una infracción leve y el blanco lo proyecta por waza-ari, ¿qué se otorga?", True, True),
    ("blue commits a slight infringement and white throws him for waza-ari, what score and penalty", True, True),
    ("¿Caer sobre un glúteo y el codo es yuko o waza-ari?", True, False),
    ("¿Cuántos shido llevan a hansoku-make?", False, True),
    ("¿Qué medidas debe tener el tatami de competición?", False, False),
])
def test_query_topics_come_from_the_domain_lexicon(query, scoring, penalty):
    assert A.query_topics(query) == {"scoring": scoring, "penalty": penalty}


def test_arbitral_guidelines_activate_by_topic_and_carry_no_query_conclusions():
    assert A.arbitral_guidelines({"scoring": False, "penalty": False}) == ""
    assert A.arbitral_guidelines({"scoring": False, "penalty": True}) == ""
    # M10c: la jerarquia multifuente (antigua 15) va unificada en la regla 11, con marcas [AUX-n] y roles.
    hierarchy = A.complementary_sources_rule(True)
    assert hierarchy.startswith("11. Fuentes Complementarias No Decisorias") and "[AUX-1]" in hierarchy
    assert "DOCTRINA_INTERPRETATIVA" in hierarchy and "REGLAMENTO_COMPLEMENTARIO" in hierarchy
    assert "[AUX-" not in A.complementary_sources_rule(False) and "[COMPLEMENTO-n]" in A.complementary_sources_rule(False)
    full = A.arbitral_guidelines({"scoring": True, "penalty": True})
    assert "16. Principio de Ventaja Unilateral" in full and "secuencia viciada" in full and "'Mate!'" in full
    assert "17. Integridad del Sistema de Puntuación" in full and "acumulación" in full
    # AUD-01: la politica del prompt no lleva conclusiones por consulta (cifras, articulos ni terminos de Q03-Q13).
    for term in ("14 segundos", "yuko", "repesca", "p199", "p151", "art. 5", "art. 7", "art. 15", "90"):
        assert term not in full.lower()


# ---------------------------------------------------------------- ADA de extremo a extremo (RRE real, LLM doble)
@pytest.fixture(scope="module")
def ada():
    return A.ArbitrationDecisionAssistant()


def test_ada_delivers_guide_context_and_synthesis_guidelines(ada, monkeypatch):
    from _ada_contract_helpers import StubLLM
    monkeypatch.delenv("ADA_QUERY_DECOMPOSITION", raising=False)
    stub = StubLLM(None)
    monkeypatch.setattr(ada, "_call_llm", stub)
    res = ada.analyze_situation(
        "Si el azul comete una infracción leve y el blanco lo proyecta por waza-ari, ¿qué puntuación y sanción "
        "corresponden?", top_k=5)
    assert stub.analysis_prompts, res.get("status")
    prompt = stub.analysis_prompts[0]
    assert "CONTEXTO DOCUMENTAL OFICIAL AUXILIAR" in prompt and "[AUX-1] DOCTRINA_INTERPRETATIVA" in prompt
    assert '"doctrine_quotes"' in prompt
    for rule in ("11. Fuentes Complementarias No Decisorias", "16. Principio de Ventaja Unilateral",
                 "17. Integridad del Sistema de Puntuación"):
        assert rule in prompt
    aux = res.get("auxiliary_context") or []
    assert aux and aux[0]["authority_level"] == 2 and aux[0]["passage_id"].startswith("EXPLANATORY_GUIDE::")
    assert all("text_original" not in a and a["quoted"] is False for a in aux)


def test_ada_passes_guide_passages_to_v4_as_support(ada, monkeypatch):
    from _ada_contract_helpers import StubLLM, grounded_answer
    seen = {}

    def fake_verify(answer, *a, **kw):
        seen.update(kw)
        return answer, {"decision": "ABSTENER", "failed_checks": ["stub"], "verification": {"removed": []},
                        "version": "V4"}
    monkeypatch.setenv("ADA_VERIFICATION_V4", "1")
    monkeypatch.delenv("ADA_QUERY_DECOMPOSITION", raising=False)
    monkeypatch.setattr(D, "FIX_ALL_VISIBLE_FIELDS", True)
    monkeypatch.setattr(A._v4, "verify", fake_verify)
    monkeypatch.setattr(ada, "_call_llm", StubLLM(analysis=lambda prompt, delivered: grounded_answer(prompt, delivered[:1])))
    ada.analyze_situation("blue commits a slight infringement and white throws him for waza-ari, what score and penalty",
                          top_k=5)
    support = seen.get("support_passages") or []
    assert support and {p["authority_level"] for p in support} <= {2, 3}
    assert all(p["passage_id"] and p["text_original"] for p in support)
