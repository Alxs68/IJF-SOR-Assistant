"""M11 - Eficiencia operativa: menos texto de entrada al LLM con la misma recuperacion y el mismo escudo V4
(offline: modelo, verificador y codificador simulados; 0 tokens de API)."""
import json
import os
import sys

import numpy as np
import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [ROOT, os.path.join(ROOT, "src"), os.path.join(ROOT, "tests")]
for _k in ("GEMINI_API_KEY", "GEMINI_API_KEY_FREE", "GEMINI_API_KEY_PAID", "GOOGLE_API_KEY", "GROQ_API_KEY"):
    os.environ[_k] = ""

import ada_assistant as A  # noqa: E402
import answer_presentation as AP  # noqa: E402
import answer_verification as V  # noqa: E402
import decision_integrity as D  # noqa: E402
import parent_child_retriever as PCR  # noqa: E402
import query_decomposition as Q  # noqa: E402
import semantic_cache as SC  # noqa: E402

LIVE_QUERY = ("Tori proyecta a uke de espalda, pero cae apoyando primero la cabeza, diferenciar apoyar de clavarse\n\n"
              "• ¿Vale la puntuación?\n• ¿Qué sanción corresponde por la acción de cabeza?\n• ¿Puede seguir en el torneo?")


@pytest.fixture(scope="module")
def rre():
    if not os.path.isfile(os.path.join(PCR.PARENT_CHILD_DIR, "children.jsonl")):
        pytest.skip("capa parent_child_v1 no generada")
    from src import rre_engine as R
    return R.ReasoningRetrievalEngine(enable_ood_detector=True)


# ------------------------------------------------------------------------------- M11a: verificador quirurgico
SENTS = [f"Rule {i}: the athlete in situation number {i} must follow procedure {i} before the referee decides."
         for i in range(1, 13)]
LONG_ID = "SOR-2026-08-P300-S001"
LONG = {"passage_id": LONG_ID, "page": 300, "text_original": "Article 99 Long article\n" + " ".join(SENTS)}


def _stub(capture):
    def call(prompt):
        capture.append(prompt)
        sents = prompt.split("ANSWER SENTENCES:")[1].strip().split("\n")
        n_q = prompt.split("QUOTES:")[1].split("EXCEPTIONS:")[0].count("\n[")
        return json.dumps({"quotes": [{"n": i, "pertinent": True} for i in range(1, n_q + 1)], "exceptions": [],
                           "answers_question": True,
                           "sentences": [{"n": i, "supported": True, "unsupported": ""} for i in range(1, len(sents) + 1)]}), {}, "stub"
    return call


def _answer(summary, quote):
    return json.dumps({"summary": summary, "normative_basis": f"Art. 99 [{LONG_ID}]", "conditions_and_exceptions": "No aplica",
                       "extended_analysis": "No aplica", "limitations": "Ninguna", "answerability": "RESPALDADA",
                       "citations": [LONG_ID], "evidence_conflicts": [],
                       "evidence_quotes": [{"passage_id": LONG_ID, "quote": quote, "supports": "x"}]}, ensure_ascii=False)


def test_verifier_receives_only_the_window_of_the_cited_quote():
    gate, prompts = D.DecisionIntegrityGate([LONG]), []
    quote = SENTS[6]
    _out, dig = V.verify(_answer(f"The athlete must follow procedure 7 [{LONG_ID}].", quote), "procedure 7?", "",
                         [LONG], [], gate, llm_call=_stub(prompts))
    ctx = dig["verification"]["verifier_context"]
    assert ctx["chars_sent"] < 0.6 * ctx["chars_full"]
    prompt = prompts[0]
    assert quote in prompt and "Article 99 Long article" in prompt
    # la primera oracion (encabezado + Rule 1) se conserva; las lejanas a la cita no
    assert SENTS[1] not in prompt and SENTS[11] not in prompt and V.WINDOW_GAP in prompt


def test_unlocatable_quote_keeps_the_full_passage():
    gate = D.DecisionIntegrityGate([LONG])
    assert V.quote_window_text(LONG, ["text that is not in the passage at all"], gate) == LONG["text_original"]
    assert V.quote_window_text(LONG, [SENTS[3]], gate, window=0) == LONG["text_original"]


def test_unknown_identifiers_are_removed_in_python_before_the_verifier():
    gate, prompts = D.DecisionIntegrityGate([LONG]), []
    fake = "SOR-2026-08-P999-S999"
    out, dig = V.verify(_answer(f"Procedure 7 applies [{LONG_ID}] and also [{fake}].", SENTS[6]), "procedure 7?", "",
                        [LONG], [], gate, llm_call=_stub(prompts))
    assert fake not in out and fake not in prompts[0]
    assert LONG_ID in json.loads(out)["summary"] and dig["decision"] == "PERMITIR"


def test_real_sor_passages_shrink_for_the_verifier(rre):
    """Medida real: pasajes SOR largos (>= 8 oraciones) citando una oracion central."""
    gate = D.DecisionIntegrityGate([])
    full = sent = n = 0
    for p in rre.passages_by_id.values():
        text = p.get("text_original") or ""
        spans = D.sentence_spans(text)
        if len(spans) < 8:
            continue
        a, b = spans[len(spans) // 2]
        quote = text[a:b].strip()
        if len(quote.split()) < 6:
            continue
        full += len(text)
        sent += len(V.quote_window_text(p, [quote], gate))
        n += 1
    assert n >= 20
    assert sent <= 0.75 * full, f"M11a: {sent}/{full} caracteres en {n} pasajes"


# ------------------------------------------------------------------------------- M11b: ventana de padres largos
def test_long_auxiliary_parents_keep_the_matched_child_in_less_text():
    idx = PCR.ParentChildIndex()
    long_ids = [pid for pid, p in idx.parents.items() if p["authority_level"] in (2, 3)
                and (len(p["text"].split()) > PCR.PC_WINDOW_MIN_WORDS or len(p["text"]) > PCR.PC_AUX_MAX_CHARS)]
    old_chars = new_chars = old_hits = new_hits = n = 0
    for pid in long_ids:
        p = idx.parents[pid]
        head = p["text"][:PCR.PC_AUX_MAX_CHARS].rsplit("\n", 1)[0][:A.AUX_MAX_CHARS]
        for cid in (c for c in p["child_ids"] if c in idx.children):
            child = idx.children[cid]["text"].strip()[:80]
            window = idx.window_text(pid, cid) or head
            assert len(window) <= max(PCR.PC_WINDOW_MAX_CHARS, len(idx.children[cid]["text"])) + 40
            old_chars, new_chars, n = old_chars + len(head), new_chars + len(window), n + 1
            old_hits, new_hits = old_hits + (child in head), new_hits + (child in window)
    assert n >= 50
    assert new_hits >= 0.95 * n and new_hits >= 2 * old_hits, (old_hits, new_hits, n)
    assert new_chars < 0.85 * old_chars, f"M11b: {new_chars}/{old_chars} caracteres"


def test_short_parent_is_not_windowed():
    idx = PCR.ParentChildIndex()
    pid = next(pid for pid, p in idx.parents.items() if len(p["text"]) < 800 and p.get("child_ids"))
    assert idx.window_text(pid, idx.parents[pid]["child_ids"][0]) is None


# ------------------------------------------------------------------------------- M11c: sin redundancia
def test_conditions_block_drops_what_the_breakdown_already_says():
    pid, other = "SOR-2026-08-P177-S193", "SOR-2026-08-P178-S193"
    struct = {"summary": "Veredicto.", "sub_answers": [
        {"id": "Q1", "verdict": "CONDICIONAL",
         "answer": f"En cadetes la técnica está prohibida y se sanciona con hansoku-make [{pid}]."}],
        "conditions_and_exceptions": (f"En cadetes la técnica está prohibida y se sanciona con hansoku-make [{pid}]. "
                                      f"En veteranos se permite con condiciones [{other}].")}
    visible, _trace = AP.compound_sections(struct, "es")
    cond = dict((f, t) for f, _ti, t in visible)["conditions_and_exceptions"]
    assert cond == f"En veteranos se permite con condiciones [{other}]."


def test_a_sentence_citing_another_passage_is_not_a_repetition():
    text = "En cadetes está prohibida [SOR-2026-08-P178-S193]."
    assert AP.drop_repeated_sentences(text, ["En cadetes está prohibida [SOR-2026-08-P177-S193]."]) == text


def test_simple_answers_keep_their_conditions_block():
    struct = {"summary": "Sí [SOR-2026-08-P177-S193].", "conditions_and_exceptions": "Sí [SOR-2026-08-P177-S193]."}
    assert [f for f, _t, _x in AP.unified_sections(struct)] == ["summary", "conditions_and_exceptions"]


def test_sub_answers_contract_forbids_repeating_integrated_conditions():
    assert "NO se repite en conditions_and_exceptions" in A.SUB_ANSWERS_KEY_TEXT


# ------------------------------------------------------------------------------- M11d: vinetas y cache
def test_bullets_of_the_live_query_become_sub_queries_with_their_context():
    d = Q.bullet_decomposition(LIVE_QUERY, "EN")
    assert d["source"] == "bullets" and len(d["sub_queries"]) == 3
    assert all(s["question_es"].startswith("Tori proyecta a uke de espalda") for s in d["sub_queries"])
    assert d["sub_queries"][1]["question_es"].endswith("¿Qué sanción corresponde por la acción de cabeza?")
    assert "•" not in json.dumps(d, ensure_ascii=False)


@pytest.mark.parametrize("query,n", [("a) ¿Primera pregunta?\nb) ¿Segunda pregunta?", 2),
                                     ("1. Pesaje\n2. Judogi\n3. Tiempo", 3), ("uno • ¿dos? • ¿tres?", 2),
                                     ("Una sola pregunta - sin viñetas", 0), ("- ¿Solo una?", 0)])
def test_explicit_bullets(query, n):
    assert len(Q.explicit_bullets(query)) == n


def _bare_ada():
    ada = A.ArbitrationDecisionAssistant.__new__(A.ArbitrationDecisionAssistant)
    ada._last_translation_usage = {}
    return ada


def test_bulleted_query_skips_the_decomposition_model(monkeypatch):
    ada, calls = _bare_ada(), []
    monkeypatch.setattr(ada, "_call_decomposition_llm", lambda p: (_ for _ in ()).throw(AssertionError("M1 llamado")),
                        raising=False)
    english = ("Tori throws uke onto the back but uke lands head first\n\n• Is the score valid?\n"
               "• Which penalty applies to the head action?\n• Can the athlete continue in the tournament?")
    monkeypatch.setattr(ada, "_translate_to_technical_english", lambda q, allow_llm=True: calls.append(q) or english,
                        raising=False)
    d = ada._decompose_query(LIVE_QUERY)
    assert calls == [Q.flatten_bullets(LIVE_QUERY)] and d["source"] == "bullets"
    assert [s["technical_en"].split(". ")[-1] for s in d["sub_queries"]] == [
        "Is the score valid?", "Which penalty applies to the head action?", "Can the athlete continue in the tournament?"]
    # Ahorro medido: el prompt de descomposicion (M1) que ya no se envia.
    assert len(Q.build_prompt(LIVE_QUERY)) > 1000


class FakeEncoder:
    """Vector por bolsa de palabras normalizado: consultas casi iguales -> coseno alto."""
    def __init__(self):
        self.vocab = {}

    def __call__(self, text):
        vec = np.zeros(256, dtype=np.float32)
        for w in SC._fold(text).split():
            vec[self.vocab.setdefault(w.strip("¿?.,"), len(self.vocab) % 256)] += 1.0
        return vec / (np.linalg.norm(vec) or 1.0)


def _certified(text="ok"):
    return {"status": "SUCCESS", "decision_integrity": {"decision": "PERMITIR"}, "analysis": text,
            "token_usage": {"prompt_tokens": 9000, "completion_tokens": 900, "total_tokens": 9900}}


BASE = "¿Cuánto dura la inmovilización para ippon en la categoría U18 del campeonato mundial de judo?"


def test_cache_hits_near_identical_certified_answer():
    cache = SC.SemanticCache(FakeEncoder())
    assert cache.store(BASE, _certified(), language="es")
    hit, info = cache.lookup(BASE.replace("judo?", "judo ?").replace("Cuánto", "cuanto"), language="es")
    assert hit["analysis"] == "ok" and info["similarity"] >= SC.SEMANTIC_CACHE_MIN_COS


@pytest.mark.parametrize("variant,language", [
    (BASE.replace("U18", "U21"), "es"),                       # otra categoria (cifra distinta)
    (BASE.replace("dura", "no dura"), "es"),                  # negacion
    (BASE, "en"),                                             # otro idioma de presentacion
    ("¿Qué sanción corresponde a un insulto al árbitro?", "es"),
])
def test_cache_guards_against_normatively_different_queries(variant, language):
    cache = SC.SemanticCache(FakeEncoder())
    cache.store(BASE, _certified(), language="es")
    assert cache.lookup(variant, language=language) == (None, None)


def test_only_certified_answers_are_cached_and_lru_is_bounded():
    cache = SC.SemanticCache(FakeEncoder(), max_items=2)
    assert not cache.store(BASE, {"status": "ABSTAIN"}, language="es")
    assert not cache.store(BASE, dict(_certified(), decision_integrity={"decision": "ABSTENER"}), language="es")
    for i in range(3):
        cache.store(f"{BASE} {i}", _certified(), language="es")
    assert len(cache) == 2


def test_ada_serves_a_cache_hit_without_calling_the_model(monkeypatch):
    monkeypatch.setenv("ADA_SEMANTIC_CACHE", "1")
    ada, core_calls = _bare_ada(), []
    ada._semcache = SC.SemanticCache(FakeEncoder())
    monkeypatch.setattr(ada, "_analyze_situation_core",
                        lambda q, **kw: core_calls.append(q) or _certified("certificada"), raising=False)
    first = ada.analyze_situation(BASE, language="es")
    second = ada.analyze_situation(BASE.replace("Cuánto", "cuanto"), language="es")
    assert len(core_calls) == 1 and first["token_usage"]["total_tokens"] == 9900
    assert second["analysis"] == "certificada" and second["token_usage"]["total_tokens"] == 0
    assert second["semantic_cache"]["hit"] is True


def test_cache_is_off_by_default(monkeypatch):
    monkeypatch.delenv("ADA_SEMANTIC_CACHE", raising=False)
    assert _bare_ada()._semantic_cache() is None


# ------------------------------------------------------------------------------- recuperacion intacta
def test_dev_r5_stays_at_or_above_baseline(rre):
    import test_m10a_stratified_retrieval as M10A
    M10A.test_dev_r5_of_the_primary_stratum_stays_at_baseline(rre)
