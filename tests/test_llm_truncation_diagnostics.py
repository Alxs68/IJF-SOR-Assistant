"""F1 - diagnostico de salida truncada del LLM (sin red: clientes y generador simulados).

Comprueba que finish_reason se propaga, que cada llamada queda registrada con su modelo, segundos y motivo de fin,
y que una respuesta truncada sigue ABSTENIDA (el diagnostico no relaja ningun control) con su causa explicada.
"""
import json
import os
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [ROOT, os.path.join(ROOT, "src"), os.path.join(ROOT, "tests")]
for _k in ("GEMINI_API_KEY", "GOOGLE_API_KEY", "GROQ_API_KEY"):
    os.environ[_k] = ""

import llm_provider as L  # noqa: E402
from _ada_contract_helpers import ZERO_USAGE, ABSTENTION_MARKER, grounded_answer  # noqa: E402


@pytest.mark.parametrize("reason,expected", [
    ("MAX_TOKENS", True), ("max_tokens", True), ("length", True),
    ("STOP", False), ("stop", False), (None, False), ("", False), ("SAFETY", False),
])
def test_is_truncated(reason, expected):
    assert L.is_truncated(reason) is expected


def _manager(monkeypatch, behaviour, primary="Gemini", policy="manual"):
    """behaviour(client) -> texto o lanza LLMProviderError; fija last_finish_reason en el cliente."""
    mgr = L.MultiProviderLLMManager(primary_provider=primary, fallback_policy=policy,
                                    gemini_api_key="k-test", groq_api_key="k-test")

    def _fake_generate(self, prompt, system_prompt=None, json_mode=False, json_schema=False):
        return behaviour(self)

    monkeypatch.setattr(L.GeminiClient, "generate", _fake_generate)
    monkeypatch.setattr(L.GroqClient, "generate", _fake_generate)
    return mgr


def test_gemini_max_tokens_marks_meta_truncated(monkeypatch):
    def beh(client):
        client.last_finish_reason = "MAX_TOKENS"
        client.last_usage = {"prompt_tokens": 10, "completion_tokens": 4096, "total_tokens": 4106, "thoughts_tokens": 900}
        return '{"summary": "cortad'
    text, meta = _manager(monkeypatch, beh).generate_with_fallback("p", json_mode=True)
    assert text.startswith("{")
    assert meta["truncated"] is True and meta["finish_reason"] == "MAX_TOKENS"
    call = meta["calls"][-1]
    assert call["provider"] == "Gemini" and call["truncated"] is True
    assert call["thoughts_tokens"] == 900 and isinstance(call["secs"], float)


def test_groq_length_marks_meta_truncated(monkeypatch):
    def beh(client):
        client.last_finish_reason = "length"
        return "{"
    _text, meta = _manager(monkeypatch, beh, primary="Groq").generate_with_fallback("p")
    assert meta["truncated"] is True and meta["calls"][-1]["provider"] == "Groq"


def test_complete_output_is_not_truncated(monkeypatch):
    def beh(client):
        client.last_finish_reason = "STOP"
        return "{}"
    _text, meta = _manager(monkeypatch, beh).generate_with_fallback("p")
    assert meta["truncated"] is False and meta["calls"][-1]["finish_reason"] == "STOP"


def test_failed_call_is_recorded_with_error_type_and_time(monkeypatch):
    def beh(client):
        raise L.LLMProviderError("timeout", error_type="TEMPORARY")
    text, meta = _manager(monkeypatch, beh, policy="automatic").generate_with_fallback("p")
    assert text is None
    assert [c["provider"] for c in meta["calls"]] == ["Gemini", "Groq"]
    assert all(c["error_type"] == "TEMPORARY" and "secs" in c for c in meta["calls"])


def test_analytical_routing_keeps_calls_of_whole_cascade(monkeypatch):
    from ada_assistant import ArbitrationDecisionAssistant
    ada = ArbitrationDecisionAssistant.__new__(ArbitrationDecisionAssistant)
    mgr = L.MultiProviderLLMManager(primary_provider="Gemini", fallback_policy="automatic",
                                    gemini_api_key="k-test", groq_api_key=None,
                                    gemini_model="gemini-flash-lite-latest")
    ada.llm_manager = mgr
    analytical = list(ArbitrationDecisionAssistant.ANALYTICAL_GEMINI_CANDIDATES)

    def _mock(prompt, **kwargs):
        model = mgr.gemini_model
        if model in analytical:
            return None, {"errors": {"Gemini": {"error_type": "TEMPORARY"}},
                          "calls": [{"provider": "Gemini", "model": model, "secs": 35.0, "error_type": "TEMPORARY"}]}
        return "{}", {"successful_provider": "Gemini", "successful_model": model, "token_usage": dict(ZERO_USAGE),
                      "calls": [{"provider": "Gemini", "model": model, "secs": 2.0, "finish_reason": "STOP"}]}

    monkeypatch.setattr(mgr, "generate_with_fallback", _mock)
    ada._active_analytical_routing = True
    try:
        _text, meta = ada._call_llm("multi-event prompt")
    finally:
        ada._active_analytical_routing = False
    assert [c["model"] for c in meta["calls"]] == analytical + ["gemini-flash-lite-latest"]
    assert sum(c["secs"] for c in meta["calls"]) == pytest.approx(35.0 * len(analytical) + 2.0)


@pytest.fixture(scope="module")
def ada():
    try:
        from ada_assistant import ArbitrationDecisionAssistant
    except Exception as e:  # pragma: no cover
        pytest.skip(f"ADA no disponible: {e}")
    return ArbitrationDecisionAssistant()


def test_truncated_answer_still_abstains_and_explains_cause(ada):
    """Una respuesta valida cortada a la mitad no puede validarse: se abstiene y el motivo dice que se corto."""
    analysis_prompts = []

    def stub(prompt):
        if "official IJF (International Judo Federation) translator" in prompt:
            return None, {"token_usage": dict(ZERO_USAGE)}
        analysis_prompts.append(prompt)
        import _ada_contract_helpers as H
        full = grounded_answer(prompt, H.delivered_primary_ids(prompt)[:1])
        cut = full[: len(full) // 2]   # JSON sin cerrar, como el de un MAX_TOKENS real
        return cut, {"successful_provider": "Gemini", "successful_model": "stub", "token_usage": dict(ZERO_USAGE),
                     "finish_reason": "MAX_TOKENS", "truncated": True}

    ada._call_llm = stub
    try:
        res = ada.analyze_situation("How many seconds of osaekomi are needed for ippon?", top_k=5)
    finally:
        del ada._call_llm
    assert analysis_prompts, "la consulta debe llegar a la llamada de analisis"
    assert res["status"] == "ABSTAIN"
    assert ABSTENTION_MARKER in res["analysis"]
    assert "límite de salida de tokens" in res["analysis"]
    di = res.get("decision_integrity") or {}
    if "DIG-00_JSON" in (di.get("failed_checks") or []):
        assert "DIG-00_TRUNCADO" in di["failed_checks"]
    json.dumps(res.get("llm_meta") or {}, default=str)   # el diagnostico es serializable
