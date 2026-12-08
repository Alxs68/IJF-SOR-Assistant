"""M11j: limpieza tipografica tras la poda de citas en V4 (tidy_punctuation). Casos genericos, sin dominio.
0 llamadas a API."""
import inspect
import os
import re
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

import answer_verification as V  # noqa: E402

PID = "SOR-2026-08-P015-S001"


def _prune(text, pids=(PID,)):
    """Retira las citas como lo hace V4 y aplica la limpieza final."""
    return V.tidy_punctuation(V._strip_ids(text, pids))


# --- Preposicion o locucion de cita huerfana ------------------------------------------------------------------

@pytest.mark.parametrize("raw, clean", [
    (f"Regla A (texto según [{PID}]).", "Regla A (texto)."),
    (f"Regla A (texto conforme a [{PID}]).", "Regla A (texto)."),
    (f"Regla A (texto de acuerdo con [{PID}]), regla B.", "Regla A (texto), regla B."),
    (f"Regla A (texto bajo [{PID}]).", "Regla A (texto)."),
    (f"Rule A (text according to [{PID}]).", "Rule A (text)."),
    (f"Rule A (text under [{PID}]).", "Rule A (text)."),
    (f"Regla A según [{PID}].", "Regla A."),
    (f"Regla A, de acuerdo con [{PID}], regla B.", "Regla A, regla B."),
])
def test_orphan_citation_preposition_after_pruning(raw, clean):
    assert _prune(raw) == clean


@pytest.mark.parametrize("raw, clean", [
    ("Regla A (texto según).", "Regla A (texto)."),
    ("Regla A (texto según ).", "Regla A (texto)."),
    ("Regla A (texto en ).", "Regla A (texto)."),
    ("Regla A (texto bajo), regla B.", "Regla A (texto), regla B."),
    ("Regla A (según).", "Regla A."),
    ("Regla A conforme a.", "Regla A."),
])
def test_orphan_preposition_before_close(raw, clean):
    assert V.tidy_punctuation(raw) == clean


# --- Grupos vacios ---------------------------------------------------------------------------------------------

@pytest.mark.parametrize("raw, clean", [
    ("Regla A ().", "Regla A."),
    ("Regla A ( ).", "Regla A."),
    ("Regla A (,).", "Regla A."),
    ("Regla A ( , ; ) y B.", "Regla A y B."),
    ("Regla A [ , ] y B.", "Regla A y B."),
    (f"Regla A ([{PID}]).", "Regla A."),
])
def test_empty_groups(raw, clean):
    assert _prune(raw) == clean


# --- Espacios y signos duplicados -----------------------------------------------------------------------------

@pytest.mark.parametrize("raw, clean", [
    ("Regla A .", "Regla A."),
    ("Regla A , regla B.", "Regla A, regla B."),
    ("Regla A (texto ) y B.", "Regla A (texto) y B."),
    ("Regla A..", "Regla A."),
    ("Regla A,.", "Regla A."),
    ("Regla A ,, regla B.", "Regla A, regla B."),
])
def test_spacing_and_duplicate_marks(raw, clean):
    assert V.tidy_punctuation(raw) == clean


# --- Lo que no debe cambiar -----------------------------------------------------------------------------------

@pytest.mark.parametrize("text", [
    "Puntos d) y e) del apartado.",
    "Regla A... y regla B.",
    "Ver [Art. 5](https://x.example/doc.pdf#page=12).",
    "Regla A (texto) según el caso.",
    "Regla A (2,5 m) y regla B.",
    "Según el apartado, regla A.",
    "Regla A (de 3 a 5 s).",
])
def test_untouched_text(text):
    assert V.tidy_punctuation(text) == text


def test_idempotent():
    raw = f"Regla A (texto según [{PID}]) ( , ). Regla B , conforme a."
    once = _prune(raw)
    assert V.tidy_punctuation(once) == once


def test_summary_is_tidied_after_sub_answers_rebuild():
    src = inspect.getsource(V.verify) if hasattr(V, "verify") else inspect.getsource(V)
    assert '_tidy_fields(obj, ("summary",), rec)' in src


# --- Cero hardcodeo -------------------------------------------------------------------------------------------

_DOMAIN_TERMS = ("judo", "shido", "hansoku", "ippon", "waza", "yuko", "tori", "uke", "cadet", "junior", "senior",
                 "tatami", "cabeza", "head", "osaekomi", "mate", "cuello")


def test_cleanup_patterns_have_no_domain_terms():
    for rx in (V._DANGLING_PREP_CLOSE, V._EMPTY_GROUP, V._DOUBLE_DOT, V._DANGLING_LINK, V._SPACE_BEFORE):
        words = set(re.findall(r"[a-zñáéíóú]{3,}", rx.pattern.lower()))
        assert not words & set(_DOMAIN_TERMS), words & set(_DOMAIN_TERMS)
    doc = (V.tidy_punctuation.__doc__ or "").lower()
    assert not [t for t in _DOMAIN_TERMS if re.search(r"\b" + t + r"\b", doc)]
