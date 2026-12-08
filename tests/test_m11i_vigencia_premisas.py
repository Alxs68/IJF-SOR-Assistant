"""M11i: vigencia estricta (la doctrina no tipificada solo en 'limitations') y fidelidad a premisas negativas.

Reglas estructurales, agnosticas al dominio: no nombran conductas, categorias, sanciones ni paginas. 0 llamadas a API."""
import inspect
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

import ada_assistant as ada  # noqa: E402
import answer_verification as v4  # noqa: E402

# Terminos de casos concretos que no deben aparecer en las reglas nuevas (cero hardcodeo).
_CASE_TERMS = ("judo", "cabeza", "head", "puente", "bridge", "diving", "clavad", "cadete", "cadet", "junior",
               "senior", "shido", "hansoku", "ippon", "waza", "tori", "uke", "pág", "page ")


def _clause(text, start, end):
    i = text.index(start)
    return text[i:text.index(end, i)]


def _no_case_terms(clause):
    low = clause.lower()
    return [t for t in _CASE_TERMS if t in low]


# --- 1. Vigencia estricta -----------------------------------------------------------------------------------------

def test_vigencia_keeps_untyped_auxiliary_out_of_main_body():
    rule = ada.complementary_sources_rule(True)
    clause = _clause(rule, "Vigencia:", "Sí puedes")
    for field in ("'summary'", "'normative_basis'", "'conditions_and_exceptions'", "'extended_analysis'",
                  "'sub_answers'", "'scenarios'"):
        assert field in clause, field
    assert "ni como alternativa operativa" in clause
    assert "EXCLUSIVAMENTE en 'limitations'" in clause
    assert "carece de tipificación en el texto vigente" in clause
    assert _no_case_terms(clause) == []


def test_vigencia_clause_also_without_auxiliary():
    assert "EXCLUSIVAMENTE en 'limitations'" in ada.complementary_sources_rule(False)


def test_verifier_retires_untyped_auxiliary_sanction_outside_limitations():
    clause = _clause(v4.PROMPT, "A sentence NOT marked (section: limitations)", "A sentence that develops")
    assert "only attributed to such a source" in clause
    assert "even if it says the SOR does not contain it" in clause
    assert "lacks typification in the rules in force" in clause
    assert _no_case_terms(clause) == []


def test_sentence_line_marks_only_limitations_section():
    lim = v4._sentence_line(0, {"field": "limitations", "text": "t", "sources": []})
    body = v4._sentence_line(1, {"field": "summary", "text": "t", "sources": ["X"]})
    assert lim == "[1] (section: limitations) t"
    assert body == "[2] (cites: X) t"


def test_build_prompt_carries_section_mark():
    p = v4.build_prompt("q", {}, [], [], [{"field": "limitations", "text": "a", "sources": []},
                                          {"field": "summary", "text": "b", "sources": []}])
    assert "[1] (section: limitations) a" in p and "[2] b" in p


# --- 2. Premisas negativas ----------------------------------------------------------------------------------------

def test_negative_premise_rule_in_analysis_prompt():
    src = inspect.getsource(ada)
    clause = _clause(src, "Fidelidad a Premisas Negativas", "\\n")
    assert "excluye expresamente una condición o circunstancia" in clause
    assert "como hipótesis principal" in clause
    assert "ni al inicio de 'summary'" in clause
    assert "solo para delimitar que no aplica" in clause
    assert _no_case_terms(clause) == []


def test_verifier_rejects_excluded_condition_as_main_hypothesis():
    clause = _clause(v4.PROMPT, "A sentence that develops, as the main hypothesis", "A sentence saying that")
    assert "QUESTION expressly excludes" in clause
    assert "falls outside the question counts as supported" in clause
    assert _no_case_terms(clause) == []


def test_verifier_prompt_still_formats():
    out = v4.PROMPT.format(support_note="", question="q", passages="p", quotes="", exceptions="", sentences="s")
    assert "(section: limitations)" in out and "expressly excludes" in out
