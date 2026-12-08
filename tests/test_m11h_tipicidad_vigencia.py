"""M11h: tipicidad de las sanciones y vigencia del SOR 2026-08 frente a las fuentes complementarias.

Solo principios estructurales: las reglas no nombran conductas, tecnicas ni casos concretos. 0 llamadas a API."""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

import ada_assistant as ada  # noqa: E402
import answer_verification as v4  # noqa: E402

# Terminos de casos concretos que no deben aparecer en las reglas nuevas (cero hardcodeo).
_CASE_TERMS = ("cabeza", "head", "diving", "clavad", "cadete", "cadet", "junior", "senior", "hansoku", "shido")


def _vigencia_text(rule):
    return rule[rule.index("Vigencia:"):]


def test_vigencia_rule_present_with_and_without_auxiliary():
    for has_aux in (True, False):
        rule = ada.complementary_sources_rule(has_aux)
        assert "SOR 2026-08 es la única edición vigente" in rule
        assert "NO es vigente" in rule
        assert "doctrine_quotes" in rule and "limitations" in rule


def test_vigencia_allows_clarifying_doctrine():
    rule = ada.complementary_sources_rule(True)
    assert "aclara cómo se aplica una regla del SOR" in rule
    assert "delimita qué supuestos quedan dentro o fuera" in rule


def test_new_rules_have_no_case_terms():
    vig = _vigencia_text(ada.complementary_sources_rule(True)).lower()
    for term in _CASE_TERMS:
        assert term not in vig, term
    note = v4.SUPPORT_NOTE.lower()
    tail = note[note.index("only edition in force"):]
    for term in _CASE_TERMS:
        assert term not in tail, term


def test_tipicidad_rule_in_analysis_prompt_source():
    import inspect
    src = inspect.getsource(ada)
    assert "Tipicidad de las Sanciones" in src
    assert "no la apliques por analogía" in src
    assert "sin sanción expresa en el SOR vigente" in src


def test_verifier_rejects_sanction_on_conduct_missing_elements():
    assert "lacks an element of the conduct the passage sanctions" in v4.PROMPT
    # El prompt sigue siendo formateable con las mismas claves.
    out = v4.PROMPT.format(support_note="", question="q", passages="p", quotes="", exceptions="", sentences="s")
    assert "lacks an element" in out


def _clause(src, start, end="\\n"):
    i = src.index(start)
    return src[i:src.index(end, i)]


def test_concurrence_rule_in_analysis_prompt_without_case_terms():
    import inspect
    clause = _clause(inspect.getsource(ada), "Concurrencia y Especialidad")
    assert "MISMA conducta" in clause
    assert "ambas coexisten" in clause
    assert "excepción o atenuante de una infracción grave general" in clause
    for term in _CASE_TERMS:
        assert term not in clause.lower(), term


def test_verifier_rejects_special_rule_as_exception_of_other_conduct():
    clause = _clause(v4.PROMPT, "a special rule for one category", ")")
    assert "exactly the same conduct" in clause
    for term in _CASE_TERMS:
        assert term not in clause.lower(), term


def test_verifier_support_note_rejects_non_current_auxiliary():
    assert "only edition in force" in v4.SUPPORT_NOTE
    assert "never override an SOR passage" in v4.SUPPORT_NOTE
