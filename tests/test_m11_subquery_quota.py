"""M11 - Cuota por subconsulta en consultas compuestas (>=3 viñetas): cada subconsulta conserva su parte del relato
y sus pasajes aunque otra domine la busqueda (offline: RRE simulado y relatos sinteticos; 0 tokens de API)."""
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [ROOT, os.path.join(ROOT, "src"), os.path.join(ROOT, "tests")]

import domain_lexicon as L  # noqa: E402
import query_decomposition as Q  # noqa: E402
import rre_engine as R  # noqa: E402
from test_multi_event_budget import _FakeRRE, _p, _text  # noqa: E402

# Relato sintetico con actores repetidos en varias oraciones («player», «alpha», «beta»): sin dominio SOR.
STORY = ("In the final period the alpha player already has two warnings and the beta player one warning. "
         "The alpha player pushes beta, who slides sideways and rests the knee to avoid sliding on the chest; "
         "without pause, alpha moves to pin beta on the floor, but during the pin both cross the painted line "
         "completely and the umpire is slow to stop play")
QUESTIONS = ["Does the alpha player earn any point when beta slides sideways?",
             "What warning applies to the beta player for resting the knee?",
             "Is the pin of the alpha player still valid beyond the painted line?",
             "If the alpha player receives a third warning at that moment, who wins?"]


def _bullet_query():
    return STORY + "\n" + "\n".join(f"• {q}" for q in QUESTIONS)


def test_focused_context_picks_the_clause_of_each_question_and_ignores_actor_words():
    expect = ["pushes beta", "pushes beta", "painted line", "two warnings"]
    for q, frag in zip(QUESTIONS, expect):
        ctx = Q.focused_context(STORY, q)
        assert frag in ctx, (q, ctx)
        assert len(ctx.split()) < len(STORY.split())                    # nunca el relato entero
    assert "painted line" not in Q.focused_context(STORY, QUESTIONS[0])  # «player/alpha» no arrastran oraciones


def test_focused_context_falls_back_to_full_context_without_overlap_or_single_clause():
    assert Q.focused_context(STORY, "Weather forecast for tomorrow?") == STORY
    single = "The alpha player pushes beta over the line"
    assert Q.focused_context(single, "Is the push valid?") == single
    assert Q.focused_context("", "Anything?") == ""


def test_bullet_decomposition_gives_each_of_four_subqueries_its_own_capped_context():
    q = _bullet_query()
    subs = Q.bullet_decomposition(q, q)["sub_queries"]
    assert [s["id"] for s in subs] == ["Q1", "Q2", "Q3", "Q4"]
    contexts = [s["question_es"][: -len(qq)] for s, qq in zip(subs, QUESTIONS)]
    for s, qq, ctx in zip(subs, QUESTIONS, contexts):
        assert s["question_es"].endswith(qq)
        assert len(ctx.split()) <= Q.SUB_CONTEXT_MAX_WORDS
    assert len(set(contexts)) >= 3                                       # el relato ya no es identico para todas


def test_four_subqueries_each_keep_their_quota_when_one_dominates():
    n = 4
    per_k, total = R.multi_event_budget(n)
    dominant = [_p(f"D{i}", _text(10 * i), f"Article {i}", i) for i in range(12)]
    # Las otras tres recuperan primero los mismos pasajes dominantes y despues los suyos.
    lists = {"s1": dominant}
    for j in (2, 3, 4):
        own = [_p(f"S{j}{k}", _text(200 + 40 * j + 10 * k), f"Article {20 + j}{k}", 100 + 10 * j + k) for k in range(4)]
        lists[f"s{j}"] = dominant[:2] + own
    eng = _FakeRRE(lists)
    base = {"status": "SUCCESS", "evidence": [], "related_passages": []}
    res = eng._retrieve_balanced_subqueries(base, ["s1", "s2", "s3", "s4"], ["d"] * n,
                                            sub_ids=["Q1", "Q2", "Q3", "Q4"], expand_graph=False)
    ids = [e["passage_id"] for e in res["evidence"]]
    assert len(ids) <= total and len(ids) == len(set(ids))
    cov = res["multi_event"]["coverage"]
    for sid, prefix in (("Q2", "S2"), ("Q3", "S3"), ("Q4", "S4")):
        assert any(pid.startswith(prefix) for pid in ids), (sid, ids)  # pasaje propio, no solo los dominantes
        assert cov[sid], sid
    assert sum(pid.startswith("D") for pid in ids) <= per_k + 2         # la dominante no se lleva todo el cupo


def test_lexicon_covers_compound_scenario_vocabulary():
    syn = L.SPANISH_TO_ENGLISH_SYNONYMS
    for es, en in (("costado", "sideways"), ("lateral", "side"), ("codo", "elbow"), ("inmovilizar", "osaekomi"),
                   ("inmovilizado", "osaekomi"), ("area", "area"), ("caida", "landing"),
                   ("seguridad", "safety"), ("competicion", "competition"), ("puntuacion", "scoring")):
        assert en in syn.get(es, "").split(), es
    assert "fuera" not in syn                                           # «fuera de juego» debe seguir fuera de dominio
    jp = {t.lower() for t in L.JAPANESE_TERMS}
    for term in ("yuko", "waza-ari", "osaekomi", "toketa"):
        assert term in jp, term


# --- M11e: precedencia temporal de hechos terminales (instruccion estructural, sin casos) ---------------------------
_JUDO_CASE_TERMS = ("ippon", "waza-ari", "yuko", "shido", "hansoku", "osaekomi", "golden", "matte", "toketa",
                    "sor-2026", "art. 1", "pág", "page 1")


def test_synthesis_prompt_carries_the_general_temporal_precedence_rule():
    import inspect

    import ada_assistant as A
    import answer_verification as V

    rule = A.TEMPORAL_PRECEDENCE_RULE
    low = rule.lower()
    for need in ("precedencia temporal", "anterior", "termina", "supuesto alternativo", "condicional", "no la asumas",
                 "[sor-...]"):
        assert need in low, need
    assert not any(t in low for t in _JUDO_CASE_TERMS)                  # el caso lo deciden los pasajes, no el prompt
    subs = [{"id": f"Q{i}", "question_es": f"pregunta {i}"} for i in range(1, 5)]
    assert rule in A.sub_answers_prompt(subs)                           # consultas con subconsultas (M3)
    assert rule in A.ArbitrationDecisionAssistant._multi_event_methodology_prompt()   # consultas multi-evento
    assert "TEMPORAL_PRECEDENCE_RULE" in inspect.getsource(A.sub_answers_prompt)
    # V4 no poda la aclaracion: la frase condicional cuenta como respaldada si los pasajes establecen la terminacion.
    vlow = V.PROMPT.lower()
    assert "would only take effect if an earlier fact had not ended the contest or procedure" in vlow
    assert not any(t in vlow for t in ("ippon", "waza-ari", "yuko", "shido", "golden score", "hansoku"))


def test_v4_keeps_the_precedence_clarification_when_the_termination_rule_is_delivered():
    """Pasajes sinteticos: el verificador simulado respalda todas las frases (lo que pide la nota de V4); las capas
    deterministas (citas literales, cifras, DIG) tampoco retiran la aclaracion de precedencia ni el CONDICIONAL."""
    import json

    import answer_verification as V
    import decision_integrity as D

    pt, pl = "SOR-2026-08-P901-S001", "SOR-2026-08-P902-S002"
    qt = "When the first event is awarded, the procedure ends immediately."
    ql = "An action started after the line has been crossed is not valid."
    passages = [{"passage_id": pt, "page": 901, "pdf_page_index": 901, "text_original": "Final period. " + qt},
                {"passage_id": pl, "page": 902, "pdf_page_index": 902, "text_original": "Boundary. " + ql}]
    gate = D.DecisionIntegrityGate(passages)
    precedence = (f"El primer hecho termina el procedimiento de inmediato [{pt}], por lo que el hecho posterior solo "
                  f"tendría efecto en el supuesto alternativo de que el primero no lo haya terminado.")
    later = f"En ese supuesto alternativo, la acción iniciada tras cruzar la línea no es válida [{pl}]."
    ans = json.dumps({
        "summary": precedence + " " + later, "normative_basis": f"[{pt}] [{pl}]",
        "conditions_and_exceptions": "No aplica", "extended_analysis": "No aplica", "limitations": "Ninguna",
        "answerability": "RESPALDADA", "citations": [], "evidence_conflicts": [],
        "evidence_quotes": [{"passage_id": pt, "quote": qt, "supports": "x"},
                            {"passage_id": pl, "quote": ql, "supports": "x"}],
        "sub_answers": [{"id": "Q1", "verdict": "SI", "answer": f"Sí: el primer hecho termina el procedimiento [{pt}]."},
                        {"id": "Q2", "verdict": "CONDICIONAL", "answer": precedence + " " + later}]},
        ensure_ascii=False)

    def all_supported(prompt):
        sents = prompt.split("ANSWER SENTENCES:")[1].strip().split("\n")
        n_q = prompt.split("QUOTES:")[1].split("EXCEPTIONS:")[0].count("\n[")
        obj = {"quotes": [{"n": i, "pertinent": True} for i in range(1, n_q + 1)], "exceptions": [],
               "answers_question": True,
               "sentences": [{"n": i, "supported": True, "unsupported": ""} for i in range(1, len(sents) + 1)]}
        return json.dumps(obj), {"prompt_tokens": 1, "completion_tokens": 1}, "stub-verifier"

    subs = [{"id": "Q1", "question_es": "¿Termina el primer hecho el procedimiento?"},
            {"id": "Q2", "question_es": "¿Es válida la acción posterior tras cruzar la línea?"}]
    out, rec = V.verify(ans, "¿Termina el primer hecho el procedimiento? ¿Es válida la acción posterior?",
                        "Does the first event end the procedure? Is the later action valid?",
                        passages, [], gate, llm_call=all_supported, sub_queries=subs)
    assert rec["decision"] == "PERMITIR"
    obj = json.loads(out)
    assert "supuesto alternativo" in obj["summary"] and pt in obj["summary"]
    q2 = {s["id"]: s for s in obj["sub_answers"]}["Q2"]
    assert q2["verdict"] == "CONDICIONAL" and "supuesto alternativo" in q2["answer"] and pt in q2["answer"]


# --- M11f: efectos implicitos de estado y restriccion temporal del relato (escenarios abstractos) -------------------
CLOCK_STORY = ("During the regular time the home side leads by two points and the away side has one caution. "
               "With five seconds left, alpha holds beta on the floor, and the end signal sounds while the hold goes on. "
               "Beta tries to escape by twisting the wrist of alpha; alpha starts bleeding from the nose and the umpire "
               "calls the doctor onto the field")
CLOCK_QUESTIONS = ["Does the hold of alpha continue after the end signal and what does alpha earn?",
                   "Is twisting the wrist allowed for beta and what caution applies?",
                   "How many times can the doctor treat the nose of alpha before alpha loses the match?",
                   "Taking everything into account, who wins the match and why?"]


def test_temporal_limit_of_the_story_reaches_interruption_and_outcome_subqueries():
    doctor_q, allowed_q = CLOCK_QUESTIONS[2], CLOCK_QUESTIONS[1]
    lead = Q.temporal_constraints(CLOCK_STORY, doctor_q)
    assert any("end signal" in s for s in lead) and any("regular time" in s for s in lead)
    assert Q.temporal_constraints(CLOCK_STORY, allowed_q) == []          # no pregunta por interrupcion ni desenlace
    ctx = Q.subquery_context(CLOCK_STORY, doctor_q, frozenset({"match"}))
    assert "doctor" in ctx and ("end signal" in ctx or "regular time" in ctx)
    assert "end signal" not in Q.subquery_context(CLOCK_STORY, allowed_q)
    q = CLOCK_STORY + "\n" + "\n".join(f"• {x}" for x in CLOCK_QUESTIONS)
    for s, qq in zip(Q.bullet_decomposition(q, q)["sub_queries"], CLOCK_QUESTIONS):
        assert s["question_es"].endswith(qq)
        assert len(s["question_es"][: -len(qq)].split()) <= Q.SUB_CONTEXT_MAX_WORDS
    by_id = {s["id"]: s["question_es"] for s in Q.bullet_decomposition(q, q)["sub_queries"]}
    assert "doctor" in by_id["Q3"] and "end signal" in by_id["Q3"]      # interrupcion con su momento
    assert "end signal" not in by_id["Q2"]                               # la pregunta de licitud no lo arrastra


def test_terms_shared_by_several_questions_do_not_choose_the_clause():
    ctx = Q.focused_context(CLOCK_STORY, CLOCK_QUESTIONS[2], frozenset({"match"}))
    assert "doctor" in ctx and "leads by two points" not in ctx


def test_indicator_vocabulary_lives_in_the_lexicon():
    assert {"tiempo", "time", "signal", "golden", "prorroga"} <= set(L.TEMPORAL_LIMIT_TERMS)
    assert {"gana", "wins", "medico", "doctor", "continua", "stop"} <= set(L.OUTCOME_INTERRUPTION_TERMS)
    import inspect
    src = inspect.getsource(Q.temporal_constraints) + inspect.getsource(Q.subquery_context)
    assert not any(t in src.lower() for t in ("tiempo", "golden", "medico", "doctor", "senal"))


def test_implicit_state_effects_step_is_in_the_synthesis_prompt_and_in_v4():
    import ada_assistant as A
    import answer_verification as V

    low = A.TEMPORAL_PRECEDENCE_RULE.lower()
    for need in ("deducción de efectos implícitos de estado", "antes de responder cada subconsulta",
                 "consecuencia procedimental", "detención", "tiempo reglamentario ya expiró", "cada eslabón",
                 "no lo deduzcas"):
        assert need in low, need
    assert not any(t in low for t in _JUDO_CASE_TERMS)
    subs = [{"id": f"Q{i}", "question_es": f"pregunta {i}"} for i in range(1, 5)]
    assert A.TEMPORAL_PRECEDENCE_RULE in A.sub_answers_prompt(subs)
    assert A.TEMPORAL_PRECEDENCE_RULE in A.ArbitrationDecisionAssistant._multi_event_methodology_prompt()
    vlow = V.PROMPT.lower()
    assert "chains procedural effects" in vlow and "judge every link against its own passage" in vlow


def test_v4_keeps_a_chained_deduction_when_each_link_is_cited():
    import json

    import answer_verification as V
    import decision_integrity as D

    pa, pb = "SOR-2026-08-P903-S001", "SOR-2026-08-P904-S002"
    qa = "Play is stopped whenever the doctor is called onto the field."
    qb = "If play is stopped after the allotted time has expired, the match ends."
    passages = [{"passage_id": pa, "page": 903, "pdf_page_index": 903, "text_original": "Medical. " + qa},
                {"passage_id": pb, "page": 904, "pdf_page_index": 904, "text_original": "Duration. " + qb}]
    gate = D.DecisionIntegrityGate(passages)
    chain = (f"Llamar al médico detiene el juego [{pa}] y, con el tiempo ya expirado, esa detención termina el "
             f"partido [{pb}].")
    ans = json.dumps({
        "summary": chain, "normative_basis": f"[{pa}] [{pb}]", "conditions_and_exceptions": "No aplica",
        "extended_analysis": "No aplica", "limitations": "Ninguna", "answerability": "RESPALDADA", "citations": [],
        "evidence_conflicts": [],
        "evidence_quotes": [{"passage_id": pa, "quote": qa, "supports": "x"},
                            {"passage_id": pb, "quote": qb, "supports": "x"}],
        "sub_answers": [{"id": "Q1", "verdict": "SI", "answer": chain}]}, ensure_ascii=False)

    def all_supported(prompt):
        sents = prompt.split("ANSWER SENTENCES:")[1].strip().split("\n")
        n_q = prompt.split("QUOTES:")[1].split("EXCEPTIONS:")[0].count("\n[")
        return json.dumps({"quotes": [{"n": i, "pertinent": True} for i in range(1, n_q + 1)], "exceptions": [],
                           "answers_question": True,
                           "sentences": [{"n": i, "supported": True, "unsupported": ""}
                                         for i in range(1, len(sents) + 1)]}), {}, "stub-verifier"

    out, rec = V.verify(ans, "¿Termina el partido al llamar al médico?", "Does the match end when the doctor is called?",
                        passages, [], gate, llm_call=all_supported,
                        sub_queries=[{"id": "Q1", "question_es": "¿Termina el partido al llamar al médico?"}])
    assert rec["decision"] == "PERMITIR"
    obj = json.loads(out)
    assert pa in obj["summary"] and pb in obj["summary"] and "termina" in obj["summary"]
    assert pa in obj["sub_answers"][0]["answer"] and pb in obj["sub_answers"][0]["answer"]


# --- M11g: expiracion del tiempo sin diluir los terminos nucleo de la subconsulta ----------------------------------
def test_temporal_lead_is_only_the_time_expression_and_adds_no_other_content_terms():
    story = ("During the regular time the home side leads by two points and the away side has one caution. "
             "With five seconds left, alpha holds beta on the floor, and the end horn sounds while the hold goes on. "
             "Beta starts bleeding and the umpire calls the doctor onto the field")
    question = "How many times can the doctor treat beta before beta loses?"
    lead = Q.temporal_constraints(story, question)
    assert lead and all(len(s.split()) <= Q.TEMPORAL_SEGMENT_MAX_WORDS for s in lead)
    for frag in lead:                       # solo indicadores temporales y palabras funcionales: nada de marcador
        assert D_stems(frag) <= Q._TEMPORAL_STEMS, frag
    assert not any("points" in s or "caution" in s or "alpha" in s for s in lead)
    ctx = Q.subquery_context(story, question)
    focused = Q.focused_context(story, question)
    assert D_stems(ctx) - D_stems(focused) <= Q._TEMPORAL_STEMS   # el foco de la subconsulta queda intacto
    assert "doctor" in ctx and "bleeding" in ctx


def D_stems(text):
    import decision_integrity as D
    return D.content_stems(text)


def test_time_expiry_expansion_keeps_the_core_terms_of_the_subquery():
    import rre_engine as R

    syn = L.SPANISH_TO_ENGLISH_SYNONYMS
    for es in ("bocina", "campana", "horn", "buzzer", "gong"):
        assert {"time", "signal", "expiry"} <= set(syn[es].split()), es
    assert "expiry" in syn["fin"].split() and "regular" in syn["reglamentario"].split()
    assert "signal" in syn["senal"].split() and "extended" in syn["prorroga"].split()
    assert "continue" in syn["continua"].split()
    assert syn["inmovilizacion"].split()[0] == "osaekomi"               # el nucleo no cambia de sentido
    eng = R.ReasoningRetrievalEngine.__new__(R.ReasoningRetrievalEngine)   # solo el tokenizador: sin corpus
    toks = set(eng._tokenize("en tiempo reglamentario suena la bocina de fin de tiempo. ¿Continúa la "
                             "inmovilización después de la bocina?"))
    assert {"time", "signal", "expiry", "regular"} <= toks                 # expiracion del tiempo, en ingles
    assert {"osaekomi", "continue", "inmovilizacion", "continua"} <= toks  # y los terminos nucleo, intactos
    en = set(eng._tokenize("Does the hold continue after the end-of-time horn sounds?"))
    assert {"time", "signal", "expiry", "continue", "hold"} <= en
