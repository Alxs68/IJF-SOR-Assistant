"""Enrutador de proveedores en 3 niveles (gemini_free -> groq_free -> gemini_paid -> local_fallback).

Sin red: GeminiClient.generate y GroqClient.generate se sustituyen por dobles que registran cada llamada.
"""
import os
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [ROOT, os.path.join(ROOT, "src")]

import llm_provider as L  # noqa: E402
import usage_tracker as U  # noqa: E402

USAGE = {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15}


@pytest.fixture
def net(monkeypatch):
    """Dobles de los clientes. behaviour[(tier)] -> texto o excepcion. Registra (nivel, modelo, prompt, kwargs)."""
    state = {"calls": [], "behaviour": {}}
    keys = {"k-free": L.TIER_GEMINI_FREE, "k-paid": L.TIER_GEMINI_PAID, "k-groq": L.TIER_GROQ_FREE}

    def _make():
        def generate(self, prompt, system_prompt=None, json_mode=False, json_schema=False, timeout=None, **kw):
            tier = keys[self.api_key]
            state["calls"].append({"tier": tier, "model": self.model, "prompt": prompt, "kw": kw})
            out = state["behaviour"].get(tier, "ok-" + tier)
            if isinstance(out, list):
                out = out.pop(0)
            if isinstance(out, Exception):
                raise out
            self.last_finish_reason = "STOP"
            self.last_usage = dict(USAGE)
            return out
        return generate

    monkeypatch.setattr(L.GeminiClient, "generate", _make())
    monkeypatch.setattr(L.GroqClient, "generate", _make())
    monkeypatch.setattr(L, "_sleep", lambda s: state.setdefault("sleeps", []).append(s))
    for k in ("GROQ_MAX_INPUT_TOKENS", "PAID_FALLBACK_MAX_PASSAGES", "LLM_503_BACKOFF",
              "LLM_MODEL_DECOMPOSITION", "LLM_MODEL_SYNTHESIS", "ADA_VERIFIER_MODEL", "GEMINI_THINKING_BUDGET"):
        monkeypatch.delenv(k, raising=False)
    return state


def _mgr(paid="k-paid", groq="k-groq", **kw):
    return L.MultiProviderLLMManager(primary_provider="Gemini", fallback_policy="automatic", gemini_api_key="k-free",
                                     groq_api_key=groq, gemini_paid_api_key=paid, **kw)


def _err(code, **kw):
    return L.LLMProviderError(f"HTTP {code}", error_type="QUOTA" if code == 429 else "TEMPORARY", status_code=code, **kw)


# ----------------------------------------------------------------- nivel 1 -> nivel 2 (M1)
@pytest.mark.parametrize("failure", [_err(429), _err(503), L.LLMProviderError("t", "TEMPORARY", is_timeout=True)])
def test_decomposition_goes_from_gemini_free_to_groq(net, failure):
    net["behaviour"][L.TIER_GEMINI_FREE] = [failure, failure]          # el 503 se reintenta una vez
    text, meta = _mgr().generate_with_fallback("decompose: short prompt", json_mode=True, task=L.TASK_DECOMPOSITION)
    assert text == "ok-groq_free" and meta["tier"] == L.TIER_GROQ_FREE and meta["successful_provider"] == "Groq"
    assert net["calls"][0]["model"] == "gemini-flash-lite-latest"     # M1: modelo economico en el nivel 1
    assert [c["tier"] for c in meta["calls"]] == [L.TIER_GEMINI_FREE, L.TIER_GROQ_FREE]
    assert meta["fallback_triggered"] is True
    assert net.get("sleeps", []) == ([2.0] if failure.status_code == 503 else [])


def test_first_tier_answers_without_touching_the_others(net):
    text, meta = _mgr().generate_with_fallback("p", task=L.TASK_SYNTHESIS)
    assert text == "ok-gemini_free" and meta["tier"] == L.TIER_GEMINI_FREE and meta["fallback_triggered"] is False
    assert [c["tier"] for c in net["calls"]] == [L.TIER_GEMINI_FREE]
    assert net["calls"][0]["model"] == "gemini-flash-latest"            # M3: modelo de sintesis


# ----------------------------------------------------------------- guardia de tokens: nivel 1 -> nivel 3
def test_payload_over_groq_guard_skips_groq_without_a_call_and_uses_paid_compacted_prompt(net, monkeypatch):
    monkeypatch.setenv("GROQ_MAX_INPUT_TOKENS", "100")
    net["behaviour"][L.TIER_GEMINI_FREE] = L.LLMProviderError("t", "TEMPORARY", is_timeout=True)
    big = "x" * 4000                                                   # ~1143 tokens estimados > 100
    text, meta = _mgr().generate_with_fallback(big, json_mode=True, task=L.TASK_SYNTHESIS, paid_prompt="compact")
    assert text == "ok-gemini_paid" and meta["tier"] == L.TIER_GEMINI_PAID
    assert [c["tier"] for c in net["calls"]] == [L.TIER_GEMINI_FREE, L.TIER_GEMINI_PAID]   # Groq nunca se llama
    assert net["calls"][1]["prompt"] == "compact" and meta["paid_prompt_compacted"] is True
    assert net["calls"][1]["model"] == "gemini-flash-latest"
    guard = [t for t in meta["tier_trace"] if t["tier"] == L.TIER_GROQ_FREE][0]
    assert guard["outcome"] == "skipped" and guard["reason"] == "guardia_tokens" and guard["estimated_tokens"] > 100
    assert "Groq" not in meta["attempted_providers"]


def test_verification_over_the_guard_reaches_paid_tier_with_gemini_overrides(net):
    net["behaviour"][L.TIER_GEMINI_FREE] = _err(429)
    big = "v" * (L.DEFAULT_GROQ_MAX_INPUT_TOKENS * 4)
    text, meta = _mgr().generate_with_fallback(big, json_mode=True, task=L.TASK_VERIFICATION,
                                                gemini_overrides={"max_output_tokens_override": 8192})
    assert meta["tier"] == L.TIER_GEMINI_PAID and text == "ok-gemini_paid"
    assert [c["tier"] for c in net["calls"]] == [L.TIER_GEMINI_FREE, L.TIER_GEMINI_PAID]
    assert all(c["kw"].get("max_output_tokens_override") == 8192 for c in net["calls"])


def test_small_payload_fits_the_guard(net):
    assert L.estimate_tokens("a" * 35) == 10
    net["behaviour"][L.TIER_GEMINI_FREE] = _err(429)
    _text, meta = _mgr().generate_with_fallback("short", task=L.TASK_SYNTHESIS)
    assert meta["tier"] == L.TIER_GROQ_FREE


# ----------------------------------------------------------------- degradacion limpia sin GEMINI_API_KEY_PAID
@pytest.mark.parametrize("paid", ["", None])
def test_without_paid_key_falls_back_to_local_cleanly(net, paid):
    net["behaviour"][L.TIER_GEMINI_FREE] = _err(429)
    net["behaviour"][L.TIER_GROQ_FREE] = _err(429)
    text, meta = _mgr(paid=paid).generate_with_fallback("p", task=L.TASK_SYNTHESIS)
    assert text is None and meta["tier"] == L.TIER_LOCAL and meta["successful_provider"] is None
    assert [c["tier"] for c in net["calls"]] == [L.TIER_GEMINI_FREE, L.TIER_GROQ_FREE]
    assert {"tier": L.TIER_GEMINI_PAID, "outcome": "skipped", "reason": "sin_clave"} in meta["tier_trace"]
    assert L.TIER_GEMINI_PAID not in meta["errors"]                    # nivel opcional: sin clave no es un error
    assert meta["attempted_providers"] == ["Gemini", "Groq"]


def test_paid_key_comes_from_environment(net, monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY_PAID", "k-paid")
    monkeypatch.setenv("GEMINI_API_KEY_FREE", "k-free")
    mgr = L.MultiProviderLLMManager(primary_provider="Gemini", groq_api_key="")
    assert mgr.gemini_api_key == "k-free" and mgr.gemini_paid_api_key == "k-paid"
    status = mgr.get_provider_status()
    assert [t["tier"] for t in status["tiers"]] == [L.TIER_GEMINI_FREE, L.TIER_GROQ_FREE, L.TIER_GEMINI_PAID]
    assert status["providers"]["Gemini"]["paid_available"] is True
    assert "k-paid" not in str(status)                                  # nunca la clave completa


def test_manual_policy_stays_on_the_primary_tier(net):
    net["behaviour"][L.TIER_GEMINI_FREE] = _err(429)
    text, meta = _mgr().generate_with_fallback("p", fallback_policy="manual")
    assert text is None and [c["tier"] for c in net["calls"]] == [L.TIER_GEMINI_FREE]


# ----------------------------------------------------------------- trazabilidad en usage_metrics.json
def test_usage_tracker_records_the_serving_tier(tmp_path):
    tracker = U.UsageTracker(filepath=str(tmp_path / "usage_metrics.json"))
    served = {"status": "SUCCESS", "token_usage": USAGE,
              "llm_meta": {"successful_provider": "Gemini", "successful_model": "gemini-flash-latest",
                           "tier": L.TIER_GEMINI_PAID,
                           "tier_trace": [{"tier": L.TIER_GEMINI_FREE, "outcome": "error", "reason": "TEMPORARY"},
                                          {"tier": L.TIER_GEMINI_PAID, "outcome": "ok"}],
                           "calls": [{"tier": L.TIER_GEMINI_PAID, "provider": "Gemini", "model": "m", "secs": 1}]}}
    U.record_user_query(tracker, "q1", served)
    m = U.record_user_query(tracker, "q2", {"status": "ABSTAIN", "llm_meta": {"tier": L.TIER_LOCAL}})
    assert m["queries_by_tier"] == {L.TIER_GEMINI_PAID: 1, L.TIER_LOCAL: 1}
    recent = m["last_query"]
    assert recent["tier"] == L.TIER_LOCAL
    first = tracker.get_metrics()
    tracker2 = U.UsageTracker(filepath=str(tmp_path / "usage_metrics.json"))   # persistido en disco
    assert tracker2.get_metrics()["queries_by_tier"] == first["queries_by_tier"]
    diag = U.query_diagnostics(served)
    assert diag["tier"] == L.TIER_GEMINI_PAID and diag["calls"][0]["tier"] == L.TIER_GEMINI_PAID


# ----------------------------------------------------------------- integracion con ADA
def test_ada_offers_paid_tier_a_prompt_with_at_most_n_passages(monkeypatch):
    from ada_assistant import ArbitrationDecisionAssistant
    monkeypatch.setenv("PAID_FALLBACK_MAX_PASSAGES", "2")
    monkeypatch.delenv("ADA_QUERY_DECOMPOSITION", raising=False)
    seen = []
    mgr = _mgr(paid="", groq="")

    def _gen(prompt, **kw):
        seen.append(kw)
        return None, {"tier": L.TIER_LOCAL, "errors": {}, "calls": []}
    monkeypatch.setattr(mgr, "generate_with_fallback", _gen)
    ada = ArbitrationDecisionAssistant(llm_manager=mgr)
    res = ada.analyze_situation("cadet head defence shido")
    analysis = [kw for kw in seen if kw.get("task") == L.TASK_SYNTHESIS]
    assert analysis and len(res["evidence"]) + len(res.get("related_passages") or []) > 2
    paid = analysis[0]["paid_prompt"]
    assert paid.count("\n\n---\n\n") <= 1                              # 2 pasajes como maximo
    assert res["status"] == "ABSTAIN" and res["llm_meta"]["tier"] == L.TIER_LOCAL


# ----------------------------------------------------------------- presupuesto de razonamiento (GEMINI_THINKING_BUDGET)
@pytest.mark.parametrize("task", [L.TASK_SYNTHESIS, L.TASK_VERIFICATION])
def test_synthesis_and_verification_get_the_default_thinking_budget(net, task):
    _mgr().generate_with_fallback("p", task=task)
    assert net["calls"][0]["kw"]["thinking_budget_override"] == L.DEFAULT_GEMINI_THINKING_BUDGET == 1024


def test_decomposition_and_untasked_calls_keep_the_model_default(net):
    _mgr().generate_with_fallback("p", json_mode=True, task=L.TASK_DECOMPOSITION)
    _mgr().generate_with_fallback("p")
    assert all("thinking_budget_override" not in c["kw"] for c in net["calls"])


def test_thinking_budget_from_environment_and_negative_disables_it(net, monkeypatch):
    monkeypatch.setenv("GEMINI_THINKING_BUDGET", "512")
    _mgr().generate_with_fallback("p", task=L.TASK_SYNTHESIS)
    monkeypatch.setenv("GEMINI_THINKING_BUDGET", "-1")
    _mgr().generate_with_fallback("p", task=L.TASK_SYNTHESIS)
    assert net["calls"][0]["kw"]["thinking_budget_override"] == 512
    assert "thinking_budget_override" not in net["calls"][1]["kw"]


def test_explicit_verifier_budget_wins_and_groq_never_gets_it(net):
    net["behaviour"][L.TIER_GEMINI_FREE] = _err(429)
    _mgr().generate_with_fallback("short", task=L.TASK_VERIFICATION,
                                  gemini_overrides={"thinking_budget_override": 256})
    assert net["calls"][0]["kw"]["thinking_budget_override"] == 256
    assert net["calls"][1]["tier"] == L.TIER_GROQ_FREE and "thinking_budget_override" not in net["calls"][1]["kw"]
