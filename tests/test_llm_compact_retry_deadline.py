"""F3 - reintento compacto tras salida truncada y plazo global de la fase de analisis (sin red: generador simulado)."""
import json
import os
import sys
import time

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [ROOT, os.path.join(ROOT, "src")]
for _k in ("GEMINI_API_KEY", "GOOGLE_API_KEY", "GROQ_API_KEY"):
    os.environ[_k] = ""

import llm_provider as L  # noqa: E402
import ada_assistant as A  # noqa: E402
from ada_assistant import ArbitrationDecisionAssistant  # noqa: E402

ZERO = {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}
VALID = json.dumps({k: "x" for k in A.CONTRACT_STR_KEYS} | {k: [] for k in A.CONTRACT_LIST_KEYS})
CUT = VALID[: len(VALID) // 2]
PROMPT = 'Contrato con "evidence_quotes"...\nConsulta del usuario / User query: q\nRespuesta JSON:'


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setenv("LLM_JSON_MODE", "1")
    monkeypatch.setenv("LLM_JSON_SCHEMA", "1")
    for k in ("LLM_QUERY_BUDGET_SECS", "LLM_TIMEOUT_GEMINI_SECS"):
        monkeypatch.delenv(k, raising=False)


def _ada(monkeypatch, behaviour, model="gemini-flash-lite-latest"):
    """behaviour(model, prompt, kwargs) -> (texto, finish_reason) o None si la llamada falla."""
    ada = ArbitrationDecisionAssistant.__new__(ArbitrationDecisionAssistant)
    mgr = L.MultiProviderLLMManager(primary_provider="Gemini", fallback_policy="automatic",
                                    gemini_api_key="k-test", groq_api_key=None, gemini_model=model)
    ada.llm_manager = mgr
    log = []

    def _gen(prompt, **kw):
        m = mgr.gemini_model
        log.append({"model": m, "prompt": prompt, "kw": kw})
        out = behaviour(m, prompt, kw)
        if out is None:
            return None, {"errors": {"Gemini": {"error_type": "TEMPORARY"}},
                          "calls": [{"provider": "Gemini", "model": m, "secs": 1.0, "error_type": "TEMPORARY"}]}
        text, fr = out
        return text, {"successful_provider": "Gemini", "successful_model": m, "token_usage": dict(ZERO),
                      "finish_reason": fr, "truncated": L.is_truncated(fr),
                      "calls": [{"provider": "Gemini", "model": m, "secs": 1.0, "finish_reason": fr}]}

    monkeypatch.setattr(mgr, "generate_with_fallback", _gen)
    return ada, log


def test_truncated_answer_is_retried_in_compact_mode(monkeypatch):
    ada, log = _ada(monkeypatch, lambda m, p, kw: (VALID, "STOP") if "MODO COMPACTO" in p else (CUT, "MAX_TOKENS"))
    text, meta = ada._call_llm(PROMPT)
    assert text == VALID
    assert len(log) == 2 and "MODO COMPACTO" not in log[0]["prompt"]
    retry = log[1]["prompt"]
    assert retry.index("MODO COMPACTO") < retry.rindex("Respuesta JSON:")      # directiva antes de la marca final
    assert retry.rstrip().endswith("Respuesta JSON:")
    jc = meta["json_contract"]
    assert jc["compact_retry"] is True and jc["valid"] is True
    assert [a["truncated"] for a in jc["attempts"]] == [True, False]
    assert len(meta["calls"]) == 2


def test_invalid_but_not_truncated_retries_same_prompt(monkeypatch):
    answers = iter([("no json", "STOP"), (VALID, "STOP")])
    ada, log = _ada(monkeypatch, lambda m, p, kw: next(answers))
    _text, meta = ada._call_llm(PROMPT)
    assert log[0]["prompt"] == log[1]["prompt"] == PROMPT
    assert meta["json_contract"]["compact_retry"] is False


def test_still_truncated_after_compact_retry_keeps_truncated_flag(monkeypatch):
    ada, _log = _ada(monkeypatch, lambda m, p, kw: (CUT, "MAX_TOKENS"))
    text, meta = ada._call_llm(PROMPT)
    assert text == CUT and meta["truncated"] is True
    assert meta["json_contract"]["valid"] is False and meta["json_contract"]["compact_retry"] is True


def test_analysis_calls_carry_global_deadline_and_translation_does_not(monkeypatch):
    monkeypatch.setenv("LLM_QUERY_BUDGET_SECS", "60")
    ada, log = _ada(monkeypatch, lambda m, p, kw: (VALID, "STOP"))
    t0 = time.time()
    ada._call_llm(PROMPT)
    assert 55 <= log[0]["kw"]["deadline"] - t0 <= 61
    ada._call_llm("Query to translate: hola")           # traduccion: sin plazo global
    assert "deadline" not in log[-1]["kw"]
    assert ada._llm_deadline is None                      # el plazo no se arrastra a la siguiente consulta


def test_budget_zero_disables_deadline(monkeypatch):
    monkeypatch.setenv("LLM_QUERY_BUDGET_SECS", "0")
    ada, log = _ada(monkeypatch, lambda m, p, kw: (VALID, "STOP"))
    ada._call_llm(PROMPT)
    assert "deadline" not in log[0]["kw"]


def test_cascade_skips_analytical_models_when_budget_only_covers_base(monkeypatch):
    # 38 s de plazo - 35 s reservados para el modelo base = ventana < MIN_CALL_SECS para los candidatos.
    monkeypatch.setenv("LLM_QUERY_BUDGET_SECS", "38")
    ada, log = _ada(monkeypatch, lambda m, p, kw: (VALID, "STOP"))
    ada._active_analytical_routing = True
    try:
        _text, meta = ada._call_llm(PROMPT)
    finally:
        ada._active_analytical_routing = False
    assert [c["model"] for c in log] == ["gemini-flash-lite-latest"]
    assert meta["analytical_routing"]["skipped_by_deadline"] == [
        m for m in ArbitrationDecisionAssistant.ANALYTICAL_GEMINI_CANDIDATES if m != "gemini-flash-lite-latest"]


def test_candidates_get_reduced_deadline_and_base_the_full_one(monkeypatch):
    monkeypatch.setenv("LLM_QUERY_BUDGET_SECS", "90")
    ada, log = _ada(monkeypatch, lambda m, p, kw: None if m != "gemini-flash-lite-latest" else (VALID, "STOP"))
    ada._active_analytical_routing = True
    try:
        ada._call_llm(PROMPT)
    finally:
        ada._active_analytical_routing = False
    cand, base = log[0]["kw"]["deadline"], log[-1]["kw"]["deadline"]
    assert base - cand == pytest.approx(L.request_timeout("Gemini"))


def test_retry_after_fallback_to_base_does_not_repeat_cascade(monkeypatch):
    def beh(m, p, kw):
        if m != "gemini-flash-lite-latest":
            return None                                    # todos los candidatos analiticos fallan
        return (VALID, "STOP") if "MODO COMPACTO" in p else (CUT, "MAX_TOKENS")
    ada, log = _ada(monkeypatch, beh)
    ada._active_analytical_routing = True
    try:
        text, _meta = ada._call_llm(PROMPT)
    finally:
        ada._active_analytical_routing = False
    n_cand = len([m for m in ArbitrationDecisionAssistant.ANALYTICAL_GEMINI_CANDIDATES if m != "gemini-flash-lite-latest"])
    assert text == VALID
    assert [c["model"] for c in log][n_cand:] == ["gemini-flash-lite-latest", "gemini-flash-lite-latest"]
    assert len(log) == n_cand + 2                         # cascada una sola vez + base + reintento en base
    assert ada._active_analytical_routing is False


def test_retry_skipped_when_global_deadline_is_exhausted(monkeypatch):
    monkeypatch.setenv("LLM_QUERY_BUDGET_SECS", "60")
    holder = {}

    def beh(m, p, kw):
        holder["ada"]._llm_deadline = time.time() - 1      # la primera llamada consume todo el plazo
        return (CUT, "MAX_TOKENS")
    ada, log = _ada(monkeypatch, beh)
    holder["ada"] = ada
    text, meta = ada._call_llm(PROMPT)
    assert len(log) == 1 and text == CUT
    assert meta["json_contract"]["retry_skipped"] == "plazo_global_agotado"


def test_manager_does_not_start_call_after_deadline(monkeypatch):
    called = []
    monkeypatch.setattr(L.GeminiClient, "generate", lambda self, *a, **k: called.append(k) or "{}")
    mgr = L.MultiProviderLLMManager(primary_provider="Gemini", fallback_policy="automatic",
                                    gemini_api_key="k-test", groq_api_key="k-test")
    text, meta = mgr.generate_with_fallback("p", deadline=time.time() + 1)
    assert text is None and not called
    assert meta["deadline_exhausted"] is True and meta["calls"][0]["error_type"] == "DEADLINE"
    assert [c["provider"] for c in meta["calls"]] == ["Gemini"]        # tampoco se intenta Groq


def test_manager_caps_call_timeout_to_remaining_time(monkeypatch):
    seen = []

    def _gen(self, prompt, system_prompt=None, json_mode=False, json_schema=False, timeout=None):
        seen.append(timeout)
        self.last_finish_reason = "STOP"
        return "{}"
    monkeypatch.setattr(L.GeminiClient, "generate", _gen)
    mgr = L.MultiProviderLLMManager(primary_provider="Gemini", fallback_policy="manual", gemini_api_key="k-test")
    mgr.generate_with_fallback("p", deadline=time.time() + 12)
    assert 10 < seen[0] <= 12
    mgr.generate_with_fallback("p", deadline=time.time() + 500)
    assert seen[1] == L.request_timeout("Gemini")
    mgr.generate_with_fallback("p")                                    # sin plazo: el cliente usa su timeout
    assert seen[2] is None


def test_compact_directive_insertion_without_marker():
    out = A._with_compact_directive("sin marca")
    assert out.startswith("sin marca") and "MODO COMPACTO" in out
