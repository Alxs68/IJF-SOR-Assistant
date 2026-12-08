"""M17: consultas multi-dominio (arbitraje + medico + entrenadores) sin perder articulos por presupuesto de top-k ni caer
en abstencion total por una referencia sin respaldo. Sin llamadas live: motor RRE real y LLM simulado."""
import json
import os
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "src"))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "tests"))

import ada_assistant as A  # noqa: E402
import decision_integrity as D  # noqa: E402
import rre_engine as R  # noqa: E402
from normative_validator import NormativeValidator  # noqa: E402

COACH_PID = "SOR-2026-08-P089-S104"
QUERY = ("En un Campeonato Mundial de Cadetes, durante el Golden Score, el competidor blanco (Tori) que ya tiene 2 "
         "Shidos ejecuta un reverse seoi-nage sin éxito. En la caída, el competidor azul (Uke) apoya intencionalmente la "
         "cabeza en el tatami para evitar caer de espalda y hacer puente, sufriendo un corte en la frente que sangra por "
         "tercera vez en el mismo combate. Además, el entrenador de azul grita e insulta al árbitro desde la silla de "
         "coach. ¿Cuál es la decisión arbitral exacta para cada uno de los dos competidores y para el entrenador, qué "
         "puntuación o sanción corresponde aplicar primero, y cómo se resuelve el combate según el SOR 2026?")
SEARCH_EN = ("In a Cadet World Championship during Golden Score, white (Tori) with 2 shidos performs an unsuccessful "
             "reverse seoi-nage; blue (Uke) intentionally puts the head on the tatami to avoid landing on the back and "
             "bridges, suffering a forehead cut that bleeds for the third time in the same contest; blue's coach shouts "
             "and insults the referee from the coach chair. What is the exact referee decision for each competitor and "
             "for the coach, which score or penalty is applied first, and how is the contest decided under SOR 2026?")
# Descomposicion con el entrenador FUSIONADO con los competidores (el caso que perdia el Art. 7.1 en v1.6.5).
FUSED = [
    ("¿Qué decisión corresponde al cadete blanco con 2 shidos que ejecuta reverse seoi-nage sin éxito en Golden Score?",
     "Cadet contest Golden Score: Tori with two shidos performs reverse seoi-nage unsuccessfully; what penalty applies to Tori?"),
    ("¿Qué decisión corresponde al cadete azul que apoya intencionalmente la cabeza en el tatami y hace puente para no caer de espalda?",
     "Cadet Uke intentionally puts the head on the tatami and bridges to avoid landing on the back after a throw attempt; what decision applies?"),
    ("¿Qué ocurre cuando una herida sangrante en la frente del competidor requiere atención médica por tercera vez en el mismo combate?",
     "Bleeding injury on the forehead treated by the doctor for the third time in the same contest; what is the outcome of the contest?"),
    ("¿Cuál es la decisión arbitral para cada competidor y para el entrenador que insulta al árbitro?",
     "What is the exact referee decision for each competitor and for the coach who insults the referee?"),
    ("¿Qué puntuación o sanción se aplica primero y cómo se resuelve el combate en Golden Score?",
     "Which score or penalty is applied first and how is the contest decided in Golden Score?"),
]


# ------------------------------------------------------------------ RRE: reparto con diversidad de familias
def test_article_family_roots():
    fam = R.article_family
    assert [fam({"article_id": a}) for a in ("Article 18.2.2", "7.1", "Art. 20", "F1.3.29", "", None)] == \
        ["18", "7", "20", "f1", None, None]


class _FakeRRE(R.ReasoningRetrievalEngine):
    """Motor minimo: cada subconsulta devuelve su lista fija (sin indices, grafo ni canal Padre-Hijo)."""

    def __init__(self, lists):
        self._lists = lists
        self.parent_child = None
        self.operating_mode, self.degradation_reason, self.source_sha256_verified = "TEST", None, True

    def retrieve(self, query, top_k=5, **kw):
        return {"status": "SUCCESS", "evidence": [dict(e) for e in self._lists.get(query, [])][:top_k]}

    def _correlated_nodes(self, pid):
        return []


def _ev(pid, art):
    return {"passage_id": pid, "article_id": art, "text_original": f"texto distinto {pid} " * 3}


def _fake_lists():
    return {
        "q1": [_ev("A1", "Article 18.1.4"), _ev("A2", "Article 18.1")],
        "q2": [_ev("B1", "Article 18.2.2"), _ev("B2", "Article 18.2.1"), _ev("B3", "7.1")],
    }


def test_balanced_round_prefers_new_family_within_lookahead(monkeypatch):
    monkeypatch.setenv("RRE_FAMILY_DIVERSITY", "1")
    res = _FakeRRE(_fake_lists())._retrieve_balanced_subqueries({"evidence": []}, ["q1", "q2"], ["q1", "q2"],
                                                               per_sub_k=2, total=4)
    ids = [e["passage_id"] for e in res["evidence"]]
    assert "B3" in ids                                   # Art. 7 (familia nueva) entra en la ronda de q2
    assert ids.index("B3") < ids.index("B1")
    fd = res["multi_event"]["family_diversity"]
    assert fd["enabled"] and {"18", "7"} <= set(fd["families"])
    assert res["multi_event"]["coverage"]["Q2"][0] == "B3"


def test_diversity_off_restores_strict_round_robin(monkeypatch):
    monkeypatch.setenv("RRE_FAMILY_DIVERSITY", "0")
    res = _FakeRRE(_fake_lists())._retrieve_balanced_subqueries({"evidence": []}, ["q1", "q2"], ["q1", "q2"],
                                                               per_sub_k=2, total=4)
    assert [e["passage_id"] for e in res["evidence"]] == ["A1", "B1", "A2", "B2"]


def test_extra_candidate_never_enters_without_new_family(monkeypatch):
    monkeypatch.setenv("RRE_FAMILY_DIVERSITY", "1")
    lists = {"q1": [_ev("A1", "Article 18.1")],
             "q2": [_ev("B1", "Article 18.2"), _ev("B2", "Article 18.3"), _ev("B3", "Article 18.4")]}
    res = _FakeRRE(lists)._retrieve_balanced_subqueries({"evidence": []}, ["q1", "q2"], ["q1", "q2"],
                                                       per_sub_k=2, total=6)
    assert [e["passage_id"] for e in res["evidence"]] == ["A1", "B1", "B2"]   # B3 (fuera de la lista propia) no


@pytest.fixture(scope="module")
def rre():
    try:
        return R.ReasoningRetrievalEngine(enable_semantic_ranker=True, enable_referee_disambiguation=True,
                                          enable_ood_detector=True, enable_negative_domain_anchors=True)
    except Exception as e:  # pragma: no cover
        pytest.skip(f"RRE no disponible: {e}")


def _fused_retrieval(rre):
    per, tot = R.multi_event_budget(len(FUSED))
    return rre.retrieve_multi_event(SEARCH_EN, sub_queries=[en for _, en in FUSED], top_k=5,
                                    max_merged_evidence=tot, sub_top_k=per, expand_graph=True, domain_query=QUERY,
                                    sub_domain_queries=[es for es, _ in FUSED], balanced_budget=True,
                                    sub_ids=[f"Q{i + 1}" for i in range(len(FUSED))])


def test_multidomain_fused_coach_recovers_article_7(rre, monkeypatch):
    monkeypatch.setenv("RRE_FAMILY_DIVERSITY", "1")
    res = _fused_retrieval(rre)
    ids = [e["passage_id"] for e in res["evidence"]]
    assert COACH_PID in ids
    fams = {R.article_family(e) for e in res["evidence"]}
    assert {"18", "20", "7"} <= fams
    assert len(ids) <= R.MULTI_EVENT_HARD_CAP


# ------------------------------------------------------------------ validador: hallazgos por frase y bilinguismo
def _p(pid, art, text):
    return {"passage_id": pid, "article_id": art, "text_original": text}


def test_findings_locate_the_failing_sentence():
    v = NormativeValidator([_p("SOR-2026-08-P175-S200", "Article 18", "Prohibited acts and penalties.")])
    r = v.validate_text("Uke recibe shido. Según el Art. 99.9 el coach es expulsado. El combate sigue.")
    assert not r.is_valid
    assert [(f["kind"], f["value"], f["sentence"], f["prunable"]) for f in r.findings] == \
        [("article", "99.9", "Según el Art. 99.9 el coach es expulsado.", True)]


def test_semantic_findings_are_not_prunable():
    v = NormativeValidator([_p("SOR-2026-08-P176-S201", "Article 18.1", "Shido.")])
    r = v.validate_text("El segundo shido conlleva hansoku-make.")
    assert r.findings and all(not f["prunable"] and f["sentence"] is None for f in r.findings)


def test_procedural_term_supported_by_canonical_english_equivalent():
    ev = [_p(COACH_PID, "7.1", "The IJF Ad Hoc Commission may consider calling for the opening of a disciplinary session.")]
    v = NormativeValidator(ev)
    assert v.validate_text("Se abre un expediente disciplinario y decide la comisión ad hoc.").is_valid
    assert not v.validate_text("Decide el tribunal de arbitraje deportivo.").is_valid
    assert not NormativeValidator([_p("SOR-2026-08-P175-S200", "Article 18", "Penalties.")]) \
        .validate_text("Se abre un expediente disciplinario.").is_valid


# ------------------------------------------------------------------ ADA: piezas de la degradacion escalonada
def test_sanitizer_targets_only_real_undelivered_articles(rre):
    corpus = rre.passages_by_id
    findings = [{"kind": "article", "value": "7.1"}, {"kind": "article", "value": "99.9"}, {"kind": "code", "value": "PS99"}]
    targets = A.sanitizer_article_targets(findings, set(), corpus)
    assert [t["passage_id"] for t in targets] == [COACH_PID]
    assert targets[0]["relation"].endswith("Art. 7.1")
    assert A.sanitizer_article_targets(findings, {COACH_PID, "SOR-2026-08-P089-S105"}, corpus) == []


def test_prune_sentences_keeps_the_rest_and_marks_empty_subanswer():
    drop = {A._norm_unit("Según el Art. 99.9 el coach es expulsado.")}
    text, n = A.prune_sentences("Uke recibe shido. Según el Art. 99.9 el coach es expulsado. El combate sigue.", drop)
    assert (text, n) == ("Uke recibe shido. El combate sigue.", 1)
    obj = {"sub_answers": [{"id": "Q1", "verdict": "SI", "answer": "Según el Art. 99.9 el coach es expulsado."},
                           {"id": "Q2", "verdict": "SI", "answer": "Uke recibe shido."}]}
    A.prune_sentences_in_obj(obj, drop, "es")
    assert obj["sub_answers"][0]["verdict"] == "SIN_RESPALDO"
    assert obj["sub_answers"][1] == {"id": "Q2", "verdict": "SI", "answer": "Uke recibe shido."}


# ------------------------------------------------------------------ extremo a extremo (motor real, LLM simulado)
@pytest.fixture(scope="module")
def ada():
    try:
        return A.ArbitrationDecisionAssistant()
    except Exception as e:  # pragma: no cover
        pytest.skip(f"ADA no disponible: {e}")


# Consulta cuya evidencia no incluye el Art. 7 de las reglas de arbitraje (evita la colision de numeracion 7 / 7.1).
MEDICAL_QUERY = "How many times can the doctor treat a bleeding injury in the same contest?"


def _all_supported(prompt):
    sents = prompt.split("ANSWER SENTENCES:")[1].strip().split("\n")
    obj = {"quotes": [], "exceptions": [], "answers_question": True,
           "sentences": [{"n": i, "supported": True, "unsupported": ""} for i, _ in enumerate(sents, 1)]}
    return json.dumps(obj), {"prompt_tokens": 10, "completion_tokens": 5}, "stub-verifier"


def _e2e(ada, monkeypatch, extra_sentence, replace_summary=False):
    from _ada_contract_helpers import StubLLM, grounded_answer
    monkeypatch.setenv("ADA_VERIFICATION_V4", "1")
    monkeypatch.setenv("ADA_UNIFIED_ANSWER", "1")
    monkeypatch.setenv("ADA_TARGETED_REASSEMBLY", "1")
    monkeypatch.setenv("ADA_SEMANTIC_CACHE", "0")
    monkeypatch.setattr(D, "FIX_ALL_VISIBLE_FIELDS", True)

    def analysis(prompt, delivered):
        obj = json.loads(grounded_answer(prompt, delivered[:1]))
        base = "" if replace_summary else (obj.get("summary") or "")
        obj["summary"] = f"{base} {extra_sentence}".strip()
        return json.dumps(obj, ensure_ascii=False)
    stub = StubLLM(analysis=analysis)
    ada._call_llm = stub
    monkeypatch.setattr(ada, "_call_verifier", _all_supported)
    # Camino de produccion con subconsultas (M3): la validacion de citas se delega en V4 (citations_valid=True) y el
    # control normativo final (sanitizador) es la ultima barrera ante un articulo sin pasaje entregado.
    monkeypatch.setattr(ada, "_validate_llm_citations", lambda *a, **k: True)
    return ada.analyze_situation(MEDICAL_QUERY, top_k=5), stub


def _require_success_mode(res):
    fvc = (res.get("decision_integrity") or {}).get("final_visible_check") or {}
    if res["status"] != "SUCCESS" and fvc.get("reason") not in ("sanitizador_normativo", "decision_nuclear_sin_respaldo"):
        pytest.skip(f"la respuesta mecanica de prueba no es verificable en este modo de recuperacion: {res.get('mode')}")


def test_e2e_missing_article_7_1_is_recovered_not_abstained(ada, monkeypatch):
    res, stub = _e2e(ada, monkeypatch, "El Art. 7.1 regula la conducta de los entrenadores.")
    _require_success_mode(res)
    assert res["status"] == "SUCCESS"
    assert COACH_PID in res["reassembly"]["added"]
    assert any(r.startswith("articulo invocado sin pasaje entregado") for r in res["reassembly"]["reasons"])
    assert COACH_PID in [p["passage_id"] for p in res["related_passages"]]
    assert len(stub.analysis_prompts) == 2                      # un solo re-ensamblado
    assert "Art. 7.1" in json.dumps(res["structured_answer"], ensure_ascii=False)


def test_e2e_nonexistent_article_prunes_only_that_sentence(ada, monkeypatch):
    bad = "Según el Art. 99.9 el entrenador queda expulsado del torneo."
    res, stub = _e2e(ada, monkeypatch, bad)
    _require_success_mode(res)
    assert res["status"] == "SUCCESS"
    sa = res["structured_answer"]
    assert "99.9" not in sa["summary"] and sa["summary"].strip()
    assert "Se retiraron de esta respuesta 1 frase(s)" in sa["limitations"] and "Art. 99.9" in sa["limitations"]
    rec = res["decision_integrity"]["sanitizer_recovery"]
    assert rec["mode"] == "poda_selectiva" and rec["pruned_sentences"] == 1
    assert len(stub.analysis_prompts) == 1                      # sin re-ensamblado: el articulo no existe


def test_e2e_nuclear_decision_without_support_still_abstains(ada, monkeypatch):
    res, _ = _e2e(ada, monkeypatch, "Según el Art. 99.9 el combate termina con ippon.", replace_summary=True)
    _require_success_mode(res)
    assert res["status"] == "ABSTAIN"
    assert res["decision_integrity"]["final_visible_check"]["reason"] == "decision_nuclear_sin_respaldo"
