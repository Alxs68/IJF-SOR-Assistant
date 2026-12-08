"""M12: defectos de la consulta de estres multi-articulo (A, B, C y D). Casos genericos, 0 llamadas a API."""
import os
import re
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

import answer_verification as V  # noqa: E402
import decision_integrity as D  # noqa: E402

A = "SOR-2026-08-P015-S001"
B = "SOR-2026-08-P016-S002"
_DOMAIN_TERMS = ("judo", "shido", "hansoku", "ippon", "waza", "yuko", "tori", "uke", "cadet", "junior", "senior",
                 "tatami", "osaekomi", "golden", "coach", "entrenador", "sangr")


def _prune(text, pids=(A,)):
    return V.tidy_punctuation(V._strip_ids(text, set(pids)))


# --- A: conjuncion huerfana tras retirar la primera de dos citas coordinadas ----------------------------------

@pytest.mark.parametrize("raw, clean", [
    (f"Se aplica según [{A}] y [{B}].", f"Se aplica según [{B}]."),
    (f"Se aplica conforme a [{A}] y al [{B}].", f"Se aplica conforme al [{B}]."),
    (f"Se aplica de acuerdo con [{A}] o [{B}].", f"Se aplica de acuerdo con [{B}]."),
    (f"It applies according to [{A}] and [{B}].", f"It applies according to [{B}]."),
    (f"Lo establecen [{A}] y [{B}].", f"Lo establecen [{B}]."),
    (f"Lo establecen [{B}] y [{A}].", f"Lo establecen [{B}]."),
    (f"Se aplica según [{A}] y del [{B}].", f"Se aplica según del [{B}]."),
])
def test_orphan_conjunction_between_citations(raw, clean):
    assert _prune(raw) == clean


@pytest.mark.parametrize("raw, clean", [
    ("Se aplica según y [X].", "Se aplica según [X]."),
    ("Se aplica conforme a y al [X].", "Se aplica conforme al [X]."),
])
def test_orphan_conjunction_in_tidy(raw, clean):
    assert V.tidy_punctuation(raw) == clean


@pytest.mark.parametrize("text", [
    "Regla A y regla B [X].",
    "Se aplica a la parte A y a la parte B [X].",
    "Puntos d) y e) del apartado [X].",
    f"Se aplica según [{B}] y la regla general.",
])
def test_legitimate_conjunctions_untouched(text):
    assert V.tidy_punctuation(text) == text


# --- D: poda de un elemento enumerado ---------------------------------------------------------------------------

def _rejoin_without(text, drop):
    units = D.prune_units(text)
    return V._rejoin(text, units, [(i, u) for i, u in enumerate(units) if i not in drop])


def test_labelled_states_renumbered_and_newlines_kept():
    text = "Estado 1: Hecho A [X].\nEstado 2: Hecho B [X].\nEstado 3: Hecho C.\nEstado 4: Hecho D [X]."
    assert _rejoin_without(text, {2}) == "Estado 1: Hecho A [X].\nEstado 2: Hecho B [X].\nEstado 3: Hecho D [X]."


def test_labelled_series_with_extra_sentences():
    text = "Paso 1: Uno. Detalle uno.\nPaso 2: Dos.\nPaso 3: Tres. Detalle tres."
    units = D.prune_units(text)
    drop = {units.index("Paso 2: Dos.")}
    assert _rejoin_without(text, drop) == "Paso 1: Uno. Detalle uno.\nPaso 2: Tres. Detalle tres."


def test_bare_numbered_list_drops_orphan_marker_and_renumbers():
    text = "Lista: 1. Uno. 2. Dos. 3. Tres."
    units = D.prune_units(text)
    assert units == ["Lista: 1.", "Uno.", "2.", "Dos.", "3.", "Tres."]
    assert _rejoin_without(text, {3}) == "Lista: 1. Uno. 2. Tres."


def test_parenthesis_numbered_list_renumbered():
    text = "1) Uno. 2) Dos. 3) Tres."
    units = D.prune_units(text)
    assert _rejoin_without(text, {1}) == "1) Uno. 2) Tres."


def test_non_consecutive_or_single_labels_untouched():
    text = "Grupo 3: Uno. Grupo 7: Dos. Grupo 9: Tres."
    assert _rejoin_without(text, {1}) == "Grupo 3: Uno. Grupo 9: Tres."
    text = "Artículo 18. Texto uno. Artículo 19. Texto dos."
    units = D.prune_units(text)
    assert _rejoin_without(text, {1}).startswith("Artículo 18.")


def test_rejoin_without_pruning_keeps_text():
    text = "Estado 1: A.\nEstado 2: B."
    units = D.prune_units(text)
    assert V._rejoin(text, units, list(enumerate(units))) == text


def test_m12a_patterns_have_no_domain_terms():
    for rx in (V._ORPHAN_CONJ, V._CONTRACTION_DUP, V._ENUM_WORD, V._ENUM_BARE):
        words = set(re.findall(r"[a-zñáéíóú]{3,}", rx.pattern.lower()))
        assert not words & set(_DOMAIN_TERMS)


# --- B: "Art. Artículo ..." ------------------------------------------------------------------------------------
import citation_render as C  # noqa: E402


@pytest.mark.parametrize("raw, ref", [
    ("Article 18.1.4", "Art. 18.1.4"),
    ("Art. Article 18.1.4", "Art. 18.1.4"),
    ("Artículo 18.1.4", "Art. 18.1.4"),
    ("18.1.4", "Art. 18.1.4"),
    ("7.1", "Art. 7.1"),
    ("Art. 5", "Art. 5"),
    ("G1.3", "Art. G1.3"),
    ("", ""),
    (None, ""),
])
def test_article_ref_is_canonical(raw, ref):
    assert C.article_ref(raw) == ref


def test_article_label_keeps_titles_and_bare_numbers():
    assert C.article_label({"article_id": "Art. Article 14"}) == "Art. 14"
    assert C.article_label({"article_id": "Artículo 14"}) == "Art. 14"
    assert C.article_label({"article_id": "7.1"}) == "7.1"
    assert C.article_label({"title": "Artistic merit"}) == "Artistic merit"


@pytest.mark.parametrize("raw, clean", [
    ("Según el Art. Artículo 18.1.4 se aplica.", "Según el Artículo 18.1.4 se aplica."),
    ("Según el Art. Article 14 se aplica.", "Según el Article 14 se aplica."),
    ("Según el Art. 7.1 se aplica.", "Según el Art. 7.1 se aplica."),
    ("Según el Artículo 18.1.4 se aplica.", "Según el Artículo 18.1.4 se aplica."),
])
def test_collapse_article_prefix(raw, clean):
    assert C.collapse_article_prefix(raw) == clean


def test_rendered_text_has_no_duplicated_article_word():
    html_out = C.render_rich_text("Se aplica el Art. Artículo 18.1.4 y el Art. Article 14 y el Art. 7.1.", {})
    assert "Art. Art" not in html_out
    assert "Art. 7.1" in html_out


def test_ada_prompt_context_uses_canonical_label():
    import inspect
    import ada_assistant as ada
    src = inspect.getsource(ada)
    assert "(Art. {ev['article_id']}" not in src and "(Art. {rel['article_id']}" not in src
    assert "article_ref(ev.get('article_id'))" in src and "article_ref(rel.get('article_id'))" in src


# --- C: disyuntiva interna y explosion de subconsultas ---------------------------------------------------------
import json  # noqa: E402

import query_decomposition as Q  # noqa: E402

STRESS_QUERY = ("En un combate de Cadetes en Golden Score, el atleta azul sangra por tercera vez de la misma herida y "
                "su entrenador entra al área sin permiso gritando instrucciones. ¿Qué consecuencias hay para el atleta "
                "y para el entrenador, qué puntuación o sanción corresponde y cuándo debe detenerse el combate? "
                "¿Quién gana?")


@pytest.mark.parametrize("query", [
    STRESS_QUERY,
    "¿Qué consecuencias hay para el entrenador, qué puntuación o sanción corresponde y cuándo se detiene?",
    "¿Qué puntuación o sanción corresponde?",
    "What score or penalty applies and when must the referee stop the contest?",
])
def test_open_question_disjunction_is_not_a_scenario(query):
    assert Q.query_shape(query)["type"] == "SIMPLE"


@pytest.mark.parametrize("query, branches", [
    ("¿Es válido o nulo?", ["válido", "nulo"]),
    ("Después de la pausa, ¿es válido o nulo?", ["válido", "nulo"]),
])
def test_true_alternatives_still_detected(query, branches):
    out = Q.query_shape(query)
    assert out["type"] == "CONTRAST" and out["branches"] == branches


def _fake_decomposition(n_explicit, n_implicit):
    subs = [{"id": f"Q{i}", "kind": "explicit", "depends_on": "", "source_span": f"parte {i}",
             "question_es": f"Pregunta explícita {i}", "technical_en": f"Explicit question {i}"}
            for i in range(1, n_explicit + 1)]
    subs += [{"id": f"Q{n_explicit + j}", "kind": "implicit", "depends_on": f"Q{j}", "source_span": "",
              "question_es": f"Dimensión implícita {j}", "technical_en": f"Implicit dimension {j}"}
             for j in range(1, n_implicit + 1)]
    return json.dumps({"sub_queries": subs, "is_compound": True, "search_query_en": "Whole question"})


def test_implicit_subqueries_are_capped(monkeypatch):
    monkeypatch.delenv("ADA_DECOMP_MAX_IMPLICIT", raising=False)
    out = Q.parse_and_validate(_fake_decomposition(4, 4), "consulta", max_n=7)
    kinds = [s["kind"] for s in out["sub_queries"]]
    assert kinds.count("explicit") == 4 and kinds.count("implicit") == Q.DEFAULT_MAX_IMPLICIT == 2
    assert [d["reason"] for d in out["dropped"]].count("tope_implicitas") == 2


@pytest.mark.parametrize("raw, val", [("0", 0), ("3", 3), ("9", 4), ("x", 2)])
def test_max_implicit_env(monkeypatch, raw, val):
    monkeypatch.setenv("ADA_DECOMP_MAX_IMPLICIT", raw)
    assert Q.max_implicit() == val


def test_prompt_states_implicit_cap():
    assert f"At most {Q.max_implicit()} implicit sub-questions" in Q.build_prompt("consulta")


def test_scenarios_not_added_to_multirule_compound():
    import inspect
    import ada_assistant as ada
    assert ada.SCENARIO_MAX_SUBQUERIES == 3
    assert "len(answer_sub_queries) < SCENARIO_MAX_SUBQUERIES" in inspect.getsource(ada)


def test_new_shape_patterns_have_no_domain_terms():
    for rx in (Q._ALTERNATIVE_Q, Q._INTERROGATIVE):
        words = set(re.findall(r"[a-zñáéíóú]{3,}", rx.pattern.lower()))
        assert not words & set(_DOMAIN_TERMS)


# --- Simulacion offline de la respuesta de estres: A, B y D juntos ------------------------------------------------

def test_stress_answer_postprocessing_offline():
    obj = {
        "summary": f"Se aplica según [{A}] y [{B}]. Se rige por el Art. Artículo 18.1.4 [{B}].",
        "extended_analysis": (f"Estado 1: Primer hecho [{B}].\nEstado 2: Segundo hecho [{B}].\n"
                              f"Estado 3: Tercer hecho [{A}].\nEstado 4: Cuarto hecho [{B}]."),
        "citations": [],
    }
    removed = []
    V._remove_citations(obj, {A}, removed, "sin cita pertinente", fields=("summary", "extended_analysis"))
    V._tidy_fields(obj, ("summary", "extended_analysis"), {})
    assert obj["summary"] == f"Se aplica según [{B}]. Se rige por el Art. Artículo 18.1.4 [{B}]."
    assert obj["extended_analysis"] == (f"Estado 1: Primer hecho [{B}].\nEstado 2: Segundo hecho [{B}].\n"
                                        f"Estado 3: Cuarto hecho [{B}].")
    assert [r["sentence"] for r in removed] == [f"Estado 3: Tercer hecho [{A}]."]
    html_out = C.render_rich_text(obj["summary"], {})
    assert "Art. Art" not in html_out and "según y" not in html_out
