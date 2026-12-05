"""F4a - presupuesto y plazos propios del verificador V4, y clasificacion de timeouts (N1). Sin red."""
import io
import json
import os
import sys
import urllib.error

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [ROOT, os.path.join(ROOT, "src")]
for _k in ("GEMINI_API_KEY", "GOOGLE_API_KEY", "GROQ_API_KEY"):
    os.environ[_k] = ""

import llm_provider as L  # noqa: E402
import ada_assistant as A  # noqa: E402

VERIFIER_ENV = ("GEMINI_THINKING_BUDGET", "ADA_VERIFIER_MAX_OUTPUT_TOKENS", "ADA_VERIFIER_THINKING_BUDGET", "ADA_VERIFIER_TIMEOUT_SECS",
                "ADA_VERIFIER_TOTAL_SECS", "LLM_THINKING_BUDGET", "LLM_MAX_OUTPUT_TOKENS")


@pytest.fixture(autouse=True)
def _clean(monkeypatch):
    for k in VERIFIER_ENV:
        monkeypatch.delenv(k, raising=False)


# ---------------------------------------------------------------- N1: timeouts
class _SlowResp(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def read(self, *a):
        raise TimeoutError("The read operation timed out")


@pytest.mark.parametrize("client_cls", [L.GeminiClient, L.GroqClient])
def test_read_timeout_is_temporary_not_content(monkeypatch, client_cls):
    # N1: antes un timeout durante response.read() caia en el 'except Exception' generico -> CONTENT.
    monkeypatch.setattr(L.urllib.request, "urlopen", lambda req, timeout=None: _SlowResp(b""))
    with pytest.raises(L.LLMProviderError) as ei:
        client_cls(api_key="k-test").generate("p")
    assert ei.value.error_type == "TEMPORARY" and ei.value.is_timeout is True


@pytest.mark.parametrize("client_cls", [L.GeminiClient, L.GroqClient])
def test_connect_timeout_is_timeout_and_other_url_errors_temporary(monkeypatch, client_cls):
    def _raise(exc):
        def _f(req, timeout=None):
            raise exc
        return _f
    monkeypatch.setattr(L.urllib.request, "urlopen", _raise(urllib.error.URLError(TimeoutError("timed out"))))
    with pytest.raises(L.LLMProviderError) as ei:
        client_cls(api_key="k-test").generate("p")
    assert ei.value.error_type == "TEMPORARY" and ei.value.is_timeout is True
    monkeypatch.setattr(L.urllib.request, "urlopen", _raise(urllib.error.URLError("connection refused")))
    with pytest.raises(L.LLMProviderError) as ei:
        client_cls(api_key="k-test").generate("p")
    assert ei.value.error_type == "TEMPORARY" and ei.value.is_timeout is False


def test_timeout_is_recorded_per_call_in_fallback_meta(monkeypatch):
    monkeypatch.setattr(L.urllib.request, "urlopen", lambda req, timeout=None: _SlowResp(b""))
    mgr = L.MultiProviderLLMManager(primary_provider="Gemini", fallback_policy="manual", gemini_api_key="k-test")
    text, meta = mgr.generate_with_fallback("p")
    assert text is None and meta["calls"][0]["error_type"] == "TEMPORARY" and meta["calls"][0]["timeout"] is True


# ------------------------------------------------------- overrides de presupuesto
def test_gemini_generate_overrides_budget_and_thinking(monkeypatch):
    seen = {}

    class _Resp(io.BytesIO):
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    def _urlopen(req, timeout=None):
        seen["payload"], seen["timeout"] = json.loads(req.data.decode("utf-8")), timeout
        body = {"candidates": [{"finishReason": "STOP", "content": {"parts": [{"text": "{}"}]}}]}
        return _Resp(json.dumps(body).encode("utf-8"))
    monkeypatch.setattr(L.urllib.request, "urlopen", _urlopen)
    L.GeminiClient(api_key="k-test").generate("p", max_output_tokens_override=8192, thinking_budget_override=0,
                                               timeout=12)
    gc = seen["payload"]["generationConfig"]
    assert gc["maxOutputTokens"] == 8192 and gc["thinkingConfig"] == {"thinkingBudget": 0} and seen["timeout"] == 12
    L.GeminiClient(api_key="k-test").generate("p")            # sin overrides: valores globales
    gc = seen["payload"]["generationConfig"]
    assert gc["maxOutputTokens"] == L.DEFAULT_MAX_OUTPUT_TOKENS and "thinkingConfig" not in gc


# ------------------------------------------------------------- verificador V4
def _fake_client(monkeypatch, finishes):
    calls = []
    it = iter(finishes)

    def _gen(self, prompt, system_prompt=None, json_mode=False, json_schema=False, timeout=None,
             max_output_tokens_override=None, thinking_budget_override=None):
        calls.append({"timeout": timeout, "max_out": max_output_tokens_override, "thinking": thinking_budget_override,
                      "json_mode": json_mode})
        self.last_finish_reason = next(it)
        self.last_usage = {"prompt_tokens": 100, "completion_tokens": 50, "total_tokens": 150, "thoughts_tokens": 10}
        return '{"sentences": []}'
    monkeypatch.setattr(L.GeminiClient, "generate", _gen)
    return calls


def _ada():
    # El verificador pasa por el gestor de 3 niveles: solo el nivel 1 (Gemini gratuito) configurado.
    ada = A.ArbitrationDecisionAssistant.__new__(A.ArbitrationDecisionAssistant)
    ada.llm_manager = L.MultiProviderLLMManager(gemini_api_key="k-test", groq_api_key="", gemini_paid_api_key="")
    return ada


def test_verifier_uses_its_own_default_budget(monkeypatch):
    calls = _fake_client(monkeypatch, ["STOP"])
    _text, usage, _model = _ada()._call_verifier("prompt")
    assert len(calls) == 1 and calls[0]["max_out"] == A.VERIFIER_DEFAULT_MAX_OUTPUT_TOKENS
    # GEMINI_THINKING_BUDGET (1024 por defecto) acota el razonamiento del verificador si no fija el suyo propio.
    assert calls[0]["json_mode"] is True and calls[0]["thinking"] == L.DEFAULT_GEMINI_THINKING_BUDGET
    assert 0 < calls[0]["timeout"] <= A.VERIFIER_DEFAULT_TIMEOUT_SECS
    assert usage["truncated"] is False and usage["finish_reason"] == "STOP"
    assert usage["completion_tokens"] == 50 and usage["attempts"] == [
        {"max_output_tokens": A.VERIFIER_DEFAULT_MAX_OUTPUT_TOKENS, "finish_reason": "STOP", "tier": "gemini_free"}]
    assert usage["tier"] == "gemini_free" and usage["provider"] == "Gemini"


def test_truncated_verdict_is_retried_once_with_double_budget(monkeypatch):
    calls = _fake_client(monkeypatch, ["MAX_TOKENS", "STOP"])
    _text, usage, _model = _ada()._call_verifier("prompt")
    assert [c["max_out"] for c in calls] == [8192, 16384]
    assert usage["truncated"] is False and usage["completion_tokens"] == 100 and usage["thoughts_tokens"] == 20


def test_verdict_still_truncated_after_retry_is_reported(monkeypatch):
    calls = _fake_client(monkeypatch, ["MAX_TOKENS", "MAX_TOKENS"])
    _text, usage, _model = _ada()._call_verifier("prompt")
    assert len(calls) == 2 and usage["truncated"] is True     # answer_verification -> modo REDUCIDA


def test_verifier_env_overrides(monkeypatch):
    monkeypatch.setenv("ADA_VERIFIER_MAX_OUTPUT_TOKENS", "4000")
    monkeypatch.setenv("ADA_VERIFIER_THINKING_BUDGET", "256")
    monkeypatch.setenv("ADA_VERIFIER_TIMEOUT_SECS", "20")
    calls = _fake_client(monkeypatch, ["STOP"])
    _ada()._call_verifier("prompt")
    assert calls[0]["max_out"] == 4000 and calls[0]["thinking"] == 256 and 19 < calls[0]["timeout"] <= 20


def test_no_retry_when_total_verifier_time_is_spent(monkeypatch):
    monkeypatch.setenv("ADA_VERIFIER_TOTAL_SECS", "1")    # menos que MIN_CALL_SECS: no cabe un segundo intento
    calls = _fake_client(monkeypatch, ["MAX_TOKENS", "STOP"])
    _text, usage, _model = _ada()._call_verifier("prompt")
    assert len(calls) == 1 and usage["truncated"] is True
    assert calls[0]["timeout"] <= 1.0
