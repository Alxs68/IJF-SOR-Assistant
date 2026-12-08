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
