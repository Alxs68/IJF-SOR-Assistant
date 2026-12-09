"""M18: glosario oficial ES->EN para el traductor y las consultas del RRE.

Caso en produccion (v1.6.6): «¿que informacion hay de los sorteos?» respondio que el SOR no contiene informacion
sobre sorteos. La Seccion 5 (5.1 Draw Regulations, 5.2/5.3 Seeding) no llegaba al prompt porque
  * el traductor podia verter «sorteos» como «raffles/lotteries» (sin glosario en el prompt),
  * la proyeccion por token partia «cabezas de serie» en «cabeza» -> head (pasajes de lesiones y hansoku-make),
  * las palabras meta («information», «available») arrastraban pasajes introductorios genericos.
Sin red: el LLM se sustituye por StubLLM (tests/_ada_contract_helpers.py).
"""
import os
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
for p in (ROOT, os.path.join(ROOT, "src"), os.path.join(ROOT, "tests")):
    if p not in sys.path:
        sys.path.insert(0, p)

import domain_lexicon as L  # noqa: E402
import ada_assistant as A  # noqa: E402
from _ada_contract_helpers import StubLLM, delivered_primary_ids  # noqa: E402


# ----------------------------------------------------------------------------------------------- glosario (puro)

def test_glossary_matches_longest_first_in_order():
    text = "como es el repechaje de cuartos de final, el sorteo y cuantos cabezas de serie hay"
    assert L.glossary_matches(text) == [
        ("repechaje de cuartos de final", "quarter-final repechage"),
        ("sorteo", "draw"),
        ("cabezas de serie", "seeding / seeded"),
    ]


def test_apply_term_glossary_rewrites_multiword_terms_only():
    assert L.apply_term_glossary("cuantos cabezas de serie hay") == "cuantos seeding seeded hay"
    assert L.apply_term_glossary("doble repechaje y falta de combatividad") == "double repechage y lack of combativity"
    # las entradas de una palabra se resuelven por SPANISH_TO_ENGLISH_SYNONYMS, no por reescritura
    assert L.apply_term_glossary("el sorteo") == "el sorteo"
    # «cabeza» suelta conserva su sentido (head)
    assert L.apply_term_glossary("golpe en la cabeza") == "golpe en la cabeza"


def test_single_word_glossary_entries_join_synonyms_without_overriding():
    syn = L.SPANISH_TO_ENGLISH_SYNONYMS
    assert syn["sorteo"] == "draw" and syn["sorteos"] == "draw"
    assert syn["repechaje"] == "repechage" and syn["combatividad"] == "combativity"
    assert syn["hemorragia"] == "bleeding"          # entrada previa intacta
    assert syn["cabeza"] == "head"                  # entrada previa intacta


def test_glossary_keys_are_folded_and_values_are_english():
    for es, en in L.OFFICIAL_TERM_GLOSSARY_ES_EN.items():
        assert es == A._fold(es), es
        assert en and not any(c in en for c in "áéíóúñ"), en


def test_query_meta_words_are_rre_stopwords():
    import rre_engine as R
    assert L.QUERY_META_WORDS <= R.STOPWORDS


# ------------------------------------------------------------------------------------- red de seguridad traductor

def test_with_glossary_terms_appends_only_missing_official_terms():
    glossary = [("sorteos", "draw"), ("cabezas de serie", "seeding / seeded")]
    assert A.with_glossary_terms("What about the raffles?", glossary) == "What about the raffles? (draw, seeding)"
    assert A.with_glossary_terms("How are seeded athletes chosen in the draw?", glossary) == \
        "How are seeded athletes chosen in the draw?"
    assert A.with_glossary_terms("Anything", []) == "Anything"
    # «drawing» no cuenta como «draw»
    assert A.with_glossary_terms("the drawings", [("sorteos", "draw")]) == "the drawings (draw)"


# --------------------------------------------------------------------------------------------- recuperacion (RRE)

@pytest.fixture(scope="module")
def ada():
    return A.ArbitrationDecisionAssistant()


def _articles(ada, ids):
    by_id = {p["passage_id"]: str(p.get("article_id")) for p in ada.rre.passages}
    return [by_id.get(i) for i in ids]


def _top5(ada, query):
    return [str(e.get("article_id")) for e in ada.rre.retrieve(query, top_k=5)["evidence"]]


@pytest.mark.parametrize("query, expected", [
    ("¿que informacion hay de los sorteos?", {"5.1"}),
    ("What information is there about the draws?", {"5.1", "5.3"}),
    ("What information is available regarding the draws?", {"5.1", "5.3"}),
    ("¿Cuántos cabezas de serie hay en los Juegos Olímpicos?", {"5.3"}),
    ("¿Cómo se realiza el sorteo en un Grand Slam y cuántos cabezas de serie hay?", {"5.2", "5.3"}),
    ("¿Cómo funciona el repechaje de cuartos de final?", {"2.5.2"}),
    ("How is the repechage arranged in a bracket of 16 athletes?", {"F1.3.10", "F1.3.16", "F1.3.17"}),
])
def test_draw_and_seeding_queries_retrieve_section_5_and_brackets(ada, query, expected):
    top = _top5(ada, query)
    assert expected <= set(top), (query, top)


def test_cabezas_de_serie_no_longer_pulls_head_injury_rules(ada):
    top = _top5(ada, "¿Cuántos cabezas de serie hay en los Juegos Olímpicos?")
    assert not any(a.startswith("Article 18") or a.startswith("Article 20") for a in top), top


@pytest.mark.parametrize("query, expected", [
    ("¿Cuándo se da shido por falta de combatividad?", "Article 18.1.1"),
    ("¿Qué pasa si un atleta tiene una hemorragia por tercera vez?", "Article 20.3.1"),
    ("How many seconds of osaekomi are needed for ippon?", "Article 7"),
])
def test_refereeing_controls_keep_their_article(ada, query, expected):
    assert expected in _top5(ada, query)


# ------------------------------------------------------------------------------------------------ flujo ADA (E2E)

def _run(ada, monkeypatch, query, translation):
    stub = StubLLM(analysis=None, translation=translation)
    monkeypatch.setattr(ada, "_call_llm", stub)
    ada.analyze_situation(query)
    return stub


def test_translator_prompt_carries_glossary_hints(ada, monkeypatch):
    stub = _run(ada, monkeypatch, "¿Cómo se realiza el sorteo y cuántos cabezas de serie hay?", None)
    prompt = stub.translation_prompts[0]
    assert "'sorteo' = draw" in prompt and "'cabezas de serie' = seeding / seeded" in prompt


def test_translator_prompt_without_glossary_terms_is_unchanged(ada, monkeypatch):
    stub = _run(ada, monkeypatch, "¿Cuántos segundos de osaekomi se necesitan para ippon?", None)
    assert stub.translation_prompts and "official SOR terms" not in stub.translation_prompts[0]


def test_production_case_raffles_translation_still_delivers_draw_regulations(ada, monkeypatch):
    """Caso en vivo: el traductor vierte «sorteos» como «raffles»; la red de seguridad anade «draw»."""
    stub = _run(ada, monkeypatch, "¿que informacion hay de los sorteos?", "What information is there about the raffles?")
    assert ada._last_search_query_en.endswith("(draw)")
    delivered = _articles(ada, delivered_primary_ids(stub.analysis_prompts[-1]))
    assert "5.1" in delivered, delivered


def test_local_projection_without_translator_delivers_seeding(ada, monkeypatch):
    stub = _run(ada, monkeypatch, "¿Cuántos cabezas de serie hay en los Juegos Olímpicos?", None)
    assert "seeding" in ada._last_search_query_en and "head" not in ada._last_search_query_en.split()
    delivered = _articles(ada, delivered_primary_ids(stub.analysis_prompts[-1]))
    assert "5.3" in delivered, delivered
