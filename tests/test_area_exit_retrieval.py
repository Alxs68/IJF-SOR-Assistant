"""M6 / H2 - salida del area de competicion (Art. 18.1.1-5, pag. 177), sin LLM.

El SOR sanciona con shido salir intencionadamente del area sin ataque en posicion valida; salir empujado o forzado
por el rival no se sanciona. Las preguntas lo formulan con otras palabras ("sin ser forzado", "steps out",
"pushed out"): el lexico central (src/domain_lexicon.py) las proyecta a los terminos del SOR. Las consultas en
ingles son las que M1 entrega al RRE; estan escritas a mano para no depender del modelo.
"""
import os
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [ROOT, os.path.join(ROOT, "src")]

import rre_engine as R  # noqa: E402
from domain_lexicon import ONTOLOGY_SPANISH_TRIGGERS, SPANISH_TO_ENGLISH_SYNONYMS  # noqa: E402

ART_18_1_1 = "SOR-2026-08-P177-S193"
PROD_RRE = {"RRE_ENABLE_SCOPE_PREFERENCE": "0", "RRE_CHANNEL_CHAMPIONS": "1", "RRE_DENSE_BACKEND": "auto",
            "RRE_UNIT_RETRIEVAL": "0"}
K2_EN = ("An athlete steps out of the contest area without being forced while attempting a technique: what penalty "
         "is given, and can the technique started inside score?")


def _tokens(query):
    return R.ReasoningRetrievalEngine._tokenize(object.__new__(R.ReasoningRetrievalEngine), query)


# ----------------------------------------------------------------- lexico (sin indices)
@pytest.mark.parametrize("word", ["salir", "sale", "forzado", "empujado", "step", "steps", "stepping", "pushed",
                                  "forced", "forces"])
def test_area_exit_words_project_to_the_sor_wording(word):
    assert {"outside", "contest", "area"} <= set(SPANISH_TO_ENGLISH_SYNONYMS[word].split())


@pytest.mark.parametrize("word", ["forzado", "empujado", "pushed", "forced"])
def test_forced_or_pushed_reaches_the_intentional_criterion(word):
    assert "intentionally" in SPANISH_TO_ENGLISH_SYNONYMS[word].split()


def test_penalty_does_not_anticipate_the_sanction():
    assert "penalty" not in SPANISH_TO_ENGLISH_SYNONYMS          # invariante: la expansion no adelanta shido
    assert "shido" not in SPANISH_TO_ENGLISH_SYNONYMS["sancion"].split()


def test_area_alone_no_longer_pulls_tatami_dimensions():
    assert "area" not in ONTOLOGY_SPANISH_TRIGGERS["TATAMI_CONTEST_AREA"]
    toks = _tokens("The athlete goes outside the contest area")
    assert "dimensions" not in toks and "metres" not in toks
    assert "dimensions" in _tokens("medidas del area de competicion")   # las palabras de medida siguen activandolo


def test_no_passage_ids_in_the_lexicon():
    import domain_lexicon
    assert "SOR-2026" not in open(domain_lexicon.__file__, encoding="utf-8").read()


# ----------------------------------------------------------------- recuperacion real (indices del corpus)
@pytest.fixture(scope="module")
def rre():
    with pytest.MonkeyPatch.context() as mp:
        for k, v in PROD_RRE.items():
            mp.setenv(k, v)
        yield R.ReasoningRetrievalEngine()


def _ids(res):
    return [e.get("passage_id") for e in (res.get("evidence") or [])]


@pytest.mark.parametrize("query", [
    "Judoka leaves the competition area to avoid an attack, what is the sanction?",
    "Si un judoka es empujado fuera del área por su rival, ¿recibe shido?",
])
def test_area_exit_questions_retrieve_article_18_1_1(rre, query):
    assert ART_18_1_1 in _ids(rre.retrieve(query, top_k=5))


OPEN = pytest.mark.xfail(strict=False, reason="M6 parcial: el canal denso no situa el Art. 18.1.1 (pasaje largo con "
                                              "muchas infracciones) y el lexico solo, sin adelantar 'shido', no lo "
                                              "lleva al top 5")


@OPEN
@pytest.mark.parametrize("query", [
    K2_EN,
    "The athlete was pushed out of the contest area by the opponent, is there a penalty?",
    "What happens when an athlete forces the opponent outside the contest area?",
    "Is shido given when both athletes step out of the mat during a grip fight?",
])
def test_area_exit_paraphrases_still_open(rre, query):
    assert ART_18_1_1 in _ids(rre.retrieve(query, top_k=5))


@OPEN
def test_k2_by_subqueries_keeps_article_18_1_1_in_the_bundle(rre):
    res = rre.retrieve_multi_event(K2_EN, [
        "What penalty does an athlete receive for going outside the contest area without being forced while "
        "attempting a technique?",
        "Can a technique started inside the contest area score if the athlete ends outside?"],
        balanced_budget=True, sub_ids=["Q1", "Q2"])
    assert ART_18_1_1 in _ids(res)
