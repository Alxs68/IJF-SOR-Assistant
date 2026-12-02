"""F2 - presupuesto de salida, razonamiento, plazos y orden del esquema (sin red: urlopen simulado)."""
import io
import json
import os
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [ROOT, os.path.join(ROOT, "src")]

import llm_provider as L  # noqa: E402

ENV = ("LLM_MAX_OUTPUT_TOKENS", "LLM_MAX_OUTPUT_TOKENS_GROQ", "LLM_THINKING_BUDGET",
       "LLM_TIMEOUT_GEMINI_SECS", "LLM_TIMEOUT_GROQ_SECS")


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch):
    for k in ENV:
        monkeypatch.delenv(k, raising=False)


class _Resp(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def _capture(monkeypatch, body):
    seen = {}

    def _fake_urlopen(req, timeout=None):
        seen["payload"] = json.loads(req.data.decode("utf-8"))
        seen["timeout"] = timeout
        return _Resp(json.dumps(body).encode("utf-8"))

    monkeypatch.setattr(L.urllib.request, "urlopen", _fake_urlopen)
    return seen


GEMINI_OK = {"candidates": [{"finishReason": "STOP", "content": {"parts": [{"text": "{}"}]}}], "usageMetadata": {}}
GROQ_OK = {"choices": [{"finish_reason": "stop", "message": {"content": "{}"}}], "usage": {}}


def test_defaults_keep_previous_behaviour(monkeypatch):
    seen = _capture(monkeypatch, GEMINI_OK)
    L.GeminiClient(api_key="k-test", model="gemini-flash-lite-latest").generate("p")
    gc = seen["payload"]["generationConfig"]
    assert gc["maxOutputTokens"] == 4096 and "thinkingConfig" not in gc
    assert seen["timeout"] == 35
    seen = _capture(monkeypatch, GROQ_OK)
    L.GroqClient(api_key="k-test").generate("p")
    assert seen["payload"]["max_tokens"] == 4096 and seen["timeout"] == 30


def test_env_overrides_budget_thinking_and_timeouts(monkeypatch):
    monkeypatch.setenv("LLM_MAX_OUTPUT_TOKENS", "8192")
    monkeypatch.setenv("LLM_THINKING_BUDGET", "0")
    monkeypatch.setenv("LLM_TIMEOUT_GEMINI_SECS", "50")
    monkeypatch.setenv("LLM_TIMEOUT_GROQ_SECS", "40")
    seen = _capture(monkeypatch, GEMINI_OK)
    L.GeminiClient(api_key="k-test", model="gemini-flash-lite-latest").generate("p")
    gc = seen["payload"]["generationConfig"]
    assert gc["maxOutputTokens"] == 8192
    assert gc["thinkingConfig"] == {"thinkingBudget": 0}
    assert seen["timeout"] == 50
    seen = _capture(monkeypatch, GROQ_OK)
    L.GroqClient(api_key="k-test").generate("p")
    assert seen["payload"]["max_tokens"] == 8192 and seen["timeout"] == 40   # Groq hereda el tope de Gemini


def test_groq_specific_budget(monkeypatch):
    monkeypatch.setenv("LLM_MAX_OUTPUT_TOKENS", "8192")
    monkeypatch.setenv("LLM_MAX_OUTPUT_TOKENS_GROQ", "6000")
    assert L.max_output_tokens("Gemini") == 8192 and L.max_output_tokens("Groq") == 6000


@pytest.mark.parametrize("raw", ["", "abc", "-5", "0"])
def test_invalid_values_fall_back_to_defaults(monkeypatch, raw):
    monkeypatch.setenv("LLM_MAX_OUTPUT_TOKENS", raw)
    monkeypatch.setenv("LLM_TIMEOUT_GEMINI_SECS", raw)
    assert L.max_output_tokens() == 4096 and L.request_timeout() == 35


def test_thinking_budget_rejects_negative(monkeypatch):
    monkeypatch.setenv("LLM_THINKING_BUDGET", "-1")
    assert L.thinking_budget() is None


def test_schema_orders_verification_fields_first_and_prose_last(monkeypatch):
    order = L.ANALYSIS_RESPONSE_SCHEMA["propertyOrdering"]
    assert sorted(order) == sorted(L.ANALYSIS_RESPONSE_SCHEMA["properties"])          # mismas claves
    assert sorted(order) == sorted(L.ANALYSIS_RESPONSE_SCHEMA["required"])            # todas obligatorias
    assert order[-1] == "extended_analysis"
    for critical in ("evidence_quotes", "answerability", "citations", "summary"):
        assert order.index(critical) < order.index("extended_analysis")
    seen = _capture(monkeypatch, GEMINI_OK)
    L.GeminiClient(api_key="k-test", model="gemini-flash-lite-latest").generate("p", json_mode=True, json_schema=True)
    sent = seen["payload"]["generationConfig"]["responseSchema"]
    assert sent["propertyOrdering"] == order
    assert sent["properties"]["evidence_quotes"]["items"]["propertyOrdering"] == ["passage_id", "quote", "supports"]
