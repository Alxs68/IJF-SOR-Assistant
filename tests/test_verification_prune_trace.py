"""F4b - trazabilidad de la poda V4 (capa de cada frase retirada, por que se vacio el resumen) y referencias normativas
o cifras de la consulta que la capa 1c no debe tratar como cifras afirmadas. Sin red; verificador LLM simulado.

Ningun control se relaja: una cifra afirmada que no esta en los pasajes citados ni en la consulta se sigue retirando.
"""
import json
import os
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [ROOT, os.path.join(ROOT, "src"), os.path.join(ROOT, "tests")]
for _k in ("GEMINI_API_KEY", "GOOGLE_API_KEY", "GROQ_API_KEY"):
    os.environ[_k] = ""

import answer_verification as V  # noqa: E402
import decision_integrity as D  # noqa: E402
from test_answer_verification import PA, PASSAGES, answer, verdict, dig_says  # noqa: E402
from usage_tracker import query_diagnostics  # noqa: E402

QUOTE = (PA, "Ippon:  20 seconds.")
QUOTE_LONG = (PA, "The referee announces Osaekomi when the hold is established.")


@pytest.fixture(scope="module")
def gate():
    return D.DecisionIntegrityGate(PASSAGES)


@pytest.fixture
def refs_on(monkeypatch):
    monkeypatch.setattr(D, "FIX_DIG06_REFS", True)


def _verify(gate, ans, llm_call, query="How many seconds of osaekomi for ippon?"):
    return V.verify(ans, query, query, PASSAGES[:1], PASSAGES[1:], gate, llm_call=llm_call)


# ------------------------------------------------------------------ referencias
@pytest.mark.parametrize("text", [
    "Según el SOR 2026-08, el combate continúa.",
    "Según el SOR (edición 2026-08), el combate continúa.",
    "Conforme al Artículo 7, párrafo 5, del reglamento.",
    "Ver el Anexo D, punto 3, y el inciso 4.",
    "Ver los numerales 4 y 5 y el subapartado 2.",
    "En el Apéndice D.2 se detalla el gesto.",
    "Per Article 7, paragraph 2, and Annex 3.",
])
def test_normative_locators_are_not_claimed_numbers(refs_on, text):
    assert V._claim_numbers(text, "q") == set()


@pytest.mark.parametrize("text,expected", [
    ("El tiempo regular es de 4 minutos.", {"4"}),
    ("Tras 3 shidos se aplica hansoku-make.", {"3"}),
    ("Se aplica a la categoría -66 kg.", {"66"}),
    ("Según el SOR 2026-08 son 4 minutos.", {"4"}),
])
def test_real_claims_are_still_numbers(refs_on, text, expected):
    assert V._claim_numbers(text, "q") == expected


def test_locators_follow_the_dig06_refs_switch(monkeypatch):
    monkeypatch.setattr(D, "FIX_DIG06_REFS", False)
    assert V._claim_numbers("Ver el párrafo 5.", "q") == {"5"}


def test_query_word_numbers():
    assert V.query_word_numbers("El competidor A recibe dos shidos y tres avisos") == {"2", "3"}
    assert V.query_word_numbers("Two shidos were given") == {"2"}
    assert V.query_word_numbers("una inmovilización en el último segundo") == set()   # sin articulos ni ordinales


# ------------------------------------------------------------- capa 1c y consulta
def test_number_written_in_words_in_query_supports_the_claim(gate, refs_on, monkeypatch):
    dig_says(gate, monkeypatch)
    ans = answer(f"Con 2 shidos y 20 segundos de osaekomi el resultado es ippon [{PA}].", [QUOTE])
    _fixed, res = _verify(gate, ans, verdict(), query="El competidor recibe dos shidos: ¿cuántos segundos de osaekomi?")
    assert res["decision"] == "PERMITIR"
    assert not [r for r in res["verification"]["removed"] if r["layer"] == "1c"]


def test_unsupported_number_is_still_removed_with_layer_1c(gate, refs_on, monkeypatch):
    dig_says(gate, monkeypatch)
    ans = answer(f"Ippon requiere 20 segundos de osaekomi [{PA}]. El combate dura 7 minutos [{PA}].", [QUOTE])
    fixed, res = _verify(gate, ans, verdict())
    removed = res["verification"]["removed"]
    assert any(r["layer"] == "1c" and "7" in r["reason"] for r in removed)
    assert "7 minutos" not in json.loads(fixed)["summary"]


# ---------------------------------------------------------------- summary_trace
def test_summary_emptied_records_layers_and_reasons(gate, refs_on, monkeypatch):
    dig_says(gate, monkeypatch)
    ans = answer(f"El combate dura 7 minutos [{PA}]. El árbitro anuncia osaekomi al establecer el control [{PA}].",
                 [QUOTE_LONG])
    _fixed, res = _verify(gate, ans, verdict(sentences_ok={1: False}))    # la frase restante: sin respaldo (capa 2)
    rec = res["verification"]
    assert res["decision"] == "ABSTENER" and "sin_respuesta_respaldada" in rec["reasons"]
    st = rec["summary_trace"]
    assert st["units_before"] == 2 and st["emptied_by_layers"] == ["1c", "2"]
    assert [r["layer"] for r in st["removed"]] == ["1c", "2"]
    diag = query_diagnostics({"decision_integrity": res})
    assert diag["verification"]["summary_trace"] == {"units_before": 2, "emptied_by_layers": ["1c", "2"]}
    assert {d["layer"] for d in diag["verification"]["removed_detail"]} == {"1c", "2"}
    assert all("sentence" not in d for d in diag["verification"]["removed_detail"])   # nunca el texto de la frase


def test_no_summary_trace_when_summary_survives(gate, refs_on, monkeypatch):
    dig_says(gate, monkeypatch)
    ans = answer(f"Ippon requiere 20 segundos de osaekomi [{PA}].", [QUOTE])
    _fixed, res = _verify(gate, ans, verdict())
    assert res["decision"] == "PERMITIR" and "summary_trace" not in res["verification"]


def test_layer_1b_for_passage_without_valid_quote(gate, refs_on, monkeypatch):
    dig_says(gate, monkeypatch)
    pb = PASSAGES[1]["passage_id"]
    ans = answer(f"Ippon requiere 20 segundos [{PA}]. El área mide lo que indica [{pb}].", [QUOTE])
    _fixed, res = _verify(gate, ans, verdict())
    assert any(r["layer"] == "1b" for r in res["verification"]["removed"])
