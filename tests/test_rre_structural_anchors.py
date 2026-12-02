"""F5 - senales de tema del RRE por anclas estructurales (articulo + concepto del texto), sin identificadores de
pasaje ni numeros de pagina fijos. Sin red ni LLM.

- Unidad: article_family, is_gesture_passage, matches_anchor y el helper del motor (_anchor_pids/_boost_anchor) con
  pasajes sinteticos.
- Corpus oficial: cada ancla se resuelve a su articulo y no queda vacia (si el corpus se re-segmenta, el test avisa).
- Motor: una consulta de conducta ya no penaliza el art. 11 (Mate, pp. 160-161) ni el art. 5 por su pagina; los
  gestos arbitrales (art. 4) siguen atenuados.
"""
import os
import re
import sys
from types import SimpleNamespace

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [ROOT, os.path.join(ROOT, "src")]
for _k in ("GEMINI_API_KEY", "GOOGLE_API_KEY", "GROQ_API_KEY"):
    os.environ[_k] = ""

from src import normative_ontology as onto  # noqa: E402
from rre_engine import ReasoningRetrievalEngine  # noqa: E402


def _p(pid, article, text, heading=None, page=1):
    return {"passage_id": pid, "article_id": article, "text_original": text,
            "heading_path": heading or [article], "pdf_page_index": page}


# ---------------------------------------------------------------------------------------------- unidad
@pytest.mark.parametrize("art,fam", [("C1.10", "C1"), ("E1.2", "E1"), ("H1.1", "H1"), ("Article 18.1.2", "Article 18"),
                                     ("", ""), (None, "")])
def test_article_family(art, fam):
    assert onto.article_family(art) == fam


def test_gesture_passage_by_article_or_heading_not_by_page():
    assert onto.is_gesture_passage(_p("a", "Article 4", "x", page=999))
    assert onto.is_gesture_passage(_p("b", "GENERAL", "x", heading=["Appendix", "Referee Gestures"]))
    # paginas que antes se penalizaban por rango (137-151, 160-161) pero que no son gestos
    assert not onto.is_gesture_passage(_p("c", "Article 5", "x", heading=["Article 5 Location"], page=151))
    assert not onto.is_gesture_passage(_p("d", "Article 11", "x", heading=["Article 11 Application of Mate"], page=160))


def test_matches_anchor_requires_article_and_concept():
    ok = _p("a", "Article 17", "When osaekomi goes beyond the limit of the safety area ...")
    wrong_article = _p("b", "Article 9", "beyond the limit of the safety area")
    no_concept = _p("c", "Article 17", "Osaekomi-waza is announced when ...")
    assert onto.matches_anchor(ok, "osaekomi_safety_area")
    assert not onto.matches_anchor(wrong_article, "osaekomi_safety_area")
    assert not onto.matches_anchor(no_concept, "osaekomi_safety_area")


def test_matches_anchor_none_and_family():
    assert onto.matches_anchor(_p("a", "Article 18.1.4", "In cadet events no head defence"), "cadet_head")
    assert not onto.matches_anchor(_p("b", "Article 18.1.4", "reverse seoi-nage in cadet events"), "cadet_head")
    assert onto.matches_anchor(_p("c", "E1.2", "Medical suspension following concussion"), "concussion_medical")
    assert not onto.matches_anchor(_p("d", "Article 20", "concussion"), "concussion_medical")


def _fake_engine(passages):
    eng = SimpleNamespace(passages=passages, passages_by_id={p["passage_id"]: p for p in passages})
    eng._anchor_pids = lambda a: ReasoningRetrievalEngine._anchor_pids(eng, a)
    return eng


def test_anchor_pids_dedup_identical_text_keeps_first_in_corpus():
    text = "If during ne-waza the athletes go out of the safety area the referee ..."
    eng = _fake_engine([_p("S179", "Article 6", text), _p("S180", "Article 7", text),
                        _p("S181", "Article 8", "unrelated")])
    assert eng._anchor_pids("newaza_outside_safety_area") == ["S179"]


def test_boost_anchor_adds_bonus_and_injects_only_when_asked():
    eng = _fake_engine([_p("A", "Article 18.2.2", "acts against the spirit of judo"),
                        _p("B", "Article 18.2.2", "other acts against the spirit of judo"),
                        _p("C", "Article 18.2.2", "ushiro-sankaku examples")])
    scores = {"A": 0.10}
    ReasoningRetrievalEngine._boost_anchor(eng, scores, "spirit_of_judo", 0.22)
    assert scores == {"A": pytest.approx(0.32)}
    ReasoningRetrievalEngine._boost_anchor(eng, scores, "spirit_of_judo", 0.22, inject=0.04)
    assert scores["B"] == pytest.approx(0.26) and "C" not in scores


# ----------------------------------------------------------------------------- codigo sin reglas fijas
def test_topic_block_has_no_fixed_passage_ids_or_page_numbers():
    src = open(os.path.join(ROOT, "src", "rre_engine.py"), encoding="utf-8").read()
    start = src.index("_scores_before_topic_rules = dict(rrf_scores)")
    end = src.index('os.environ.get("RRE_TOPIC_BOOSTS"')
    block = src[start:end]
    assert not re.search(r"SOR-\d{4}-\d{2}-P\d+", block)
    assert not re.search(r"pdf_page_index\"?\)?\s*(==|in\b|<=|>=|<|>)", block)
    assert not re.search(r"\bpage\s*(==|in\b|<=|>=)|\d+\s*<=\s*page", block)


# ---------------------------------------------------------------------------------------- corpus y motor
@pytest.fixture(scope="module")
def rre():
    return ReasoningRetrievalEngine(enable_ood_detector=True)


EXPECTED_ARTICLES = {
    "osaekomi_safety_area": {"Article 17"}, "newaza_outside_contest_area": {"Article 5"},
    "uke_bridge": {"Article 14"}, "head_diving": {"Article 18.2.1", "Article 18.2.2"},
    "cadet_reverse_seoi": {"Article 18.1.4"}, "cadet_head": {"Article 18.1.4"}, "spirit_of_judo": {"Article 18.2.2"},
    "grip_pistol_pocket_cross": {"Article 18.1.2"}, "grip_under_belt": {"Article 18.1.2"},
    "grip_leg_trousers": {"Article 18.1.2"}, "grip_break_inside_interlock": {"Article 18.1.2"},
}


@pytest.mark.parametrize("anchor", sorted(onto.TOPIC_ANCHORS))
def test_every_anchor_resolves_in_official_corpus(rre, anchor):
    pids = rre._anchor_pids(anchor)
    assert pids, f"el ancla {anchor} no encuentra pasajes: revisar tras re-segmentar el corpus"
    if anchor in EXPECTED_ARTICLES:
        assert {rre.passages_by_id[p]["article_id"] for p in pids} <= EXPECTED_ARTICLES[anchor]


def _scores(rre, query, flag, monkeypatch):
    monkeypatch.setenv("RRE_TOPIC_BOOSTS", flag)
    res = rre.retrieve(query, top_k=12)
    return {e["passage_id"]: e for e in res["evidence"]}


def test_conduct_query_no_longer_penalizes_mate_and_location_by_page(rre, monkeypatch):
    q = "insult to the opponent after mate in ne-waza outside the contest area"
    on, off = _scores(rre, q, "1", monkeypatch), _scores(rre, q, "0", monkeypatch)
    mate = [pid for pid, e in off.items() if rre.passages_by_id[pid].get("article_id") == "Article 11"]
    assert mate, "la consulta debe recuperar el art. 11 sin reglas"
    for pid in mate:   # el art. 11 (pp. 160-161) conserva su puntuacion: ya no se multiplica por 0.10
        assert pid in on and on[pid]["score"] == pytest.approx(off[pid]["score"])
    top2 = list(on)[:2]
    assert {rre.passages_by_id[p]["article_id"] for p in top2} == {"Article 18.2.2"}


def test_conduct_query_still_dampens_referee_gestures(rre, monkeypatch):
    q = "insulting gesture to the referee: is it against the spirit of judo?"
    on, off = _scores(rre, q, "1", monkeypatch), _scores(rre, q, "0", monkeypatch)
    gestures = [pid for pid in off if onto.is_gesture_passage(rre.passages_by_id[pid])]
    assert gestures, "la consulta debe recuperar gestos arbitrales sin reglas"
    for pid in gestures:   # atenuados (x0.10): bajan de puntuacion o salen del top
        assert pid not in on or on[pid]["score"] < off[pid]["score"]
