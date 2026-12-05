"""F1b - el diagnostico de cada consulta (llamadas, corte, verificacion) se persiste en usage_metrics.json."""
import json
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "src"))

from usage_tracker import UsageTracker, record_user_query, query_diagnostics, MAX_DIAG_CALLS  # noqa: E402

RES_TRUNCATED = {
    "status": "ABSTAIN",
    "token_usage": {"prompt_tokens": 15000, "completion_tokens": 4096, "total_tokens": 19096},
    "llm_meta": {
        "successful_provider": "Gemini", "successful_model": "gemini-flash-lite-latest",
        "finish_reason": "MAX_TOKENS", "truncated": True,
        "search_query_en": "Side landing without back contact: ippon or waza-ari?",
        "calls": [
            {"provider": "Gemini", "model": "gemini-flash-latest", "secs": 35.01, "error_type": "TEMPORARY"},
            {"provider": "Gemini", "model": "gemini-flash-lite-latest", "secs": 18.4, "finish_reason": "MAX_TOKENS",
             "truncated": True, "thoughts_tokens": 0, "message": "no se guarda"},
        ],
        "json_contract": {"valid": False, "attempts": [
            {"provider": "Gemini", "problems": ["json_invalido"], "finish_reason": "MAX_TOKENS", "truncated": True}]},
        "tier": "gemini_paid",
        "tier_trace": [{"tier": "gemini_free", "outcome": "error", "reason": "TEMPORARY", "status_code": None},
                       {"tier": "groq_free", "outcome": "skipped", "reason": "guardia_tokens",
                        "estimated_tokens": 9000, "limit": 6500},
                       {"tier": "gemini_paid", "outcome": "ok"}],
    },
    "decision_integrity": {"decision": "ABSTENER", "failed_checks": ["DIG-00_JSON", "DIG-00_TRUNCADO"],
                           "verification": {"mode": "LLM", "reasons": ["DIG-00_JSON"], "removed": [],
                                            "verifier": None}},
}


def test_diagnostics_capture_calls_truncation_and_reasons():
    d = query_diagnostics(RES_TRUNCATED)
    assert d["status"] == "ABSTAIN" and d["truncated"] is True and d["finish_reason"] == "MAX_TOKENS"
    assert [c["model"] for c in d["calls"]] == ["gemini-flash-latest", "gemini-flash-lite-latest"]
    assert d["calls"][0]["error_type"] == "TEMPORARY"
    assert all("message" not in c for c in d["calls"])          # nunca mensajes del proveedor
    assert d["llm_secs_total"] == 53.41
    assert d["failed_checks"] == ["DIG-00_JSON", "DIG-00_TRUNCADO"]
    assert d["verification_reasons"] == ["DIG-00_JSON"]
    assert d["json_contract"]["attempts"][0]["truncated"] is True
    assert d["tier"] == "gemini_paid"
    assert [t["outcome"] for t in d["tier_trace"]] == ["error", "skipped", "ok"]
    assert "estimated_tokens" not in d["tier_trace"][1]
    assert d["search_query_en"].startswith("Side landing")


def test_diagnostics_of_local_or_empty_result():
    d = query_diagnostics({})
    assert d["status"] is None and d["truncated"] is False and d["calls"] == []
    assert "verification" not in d and "json_contract" not in d


def test_calls_are_capped():
    res = {"llm_meta": {"calls": [{"provider": "Gemini", "model": f"m{i}", "secs": 1.0} for i in range(20)]}}
    d = query_diagnostics(res)
    assert len(d["calls"]) == MAX_DIAG_CALLS and d["calls_omitted"] == 20 - MAX_DIAG_CALLS
    assert d["llm_secs_total"] == 20.0


def test_record_user_query_persists_diagnostics_with_accents(tmp_path):
    path = tmp_path / "usage_metrics.json"
    tracker = UsageTracker(filepath=str(path))
    query = "¿Qué artículo del SOR establece que toda caída lateral debe puntuarse?"
    record_user_query(tracker, query, RES_TRUNCATED)
    raw = path.read_bytes()
    assert "caída".encode("utf-8") in raw and b"\\u00ed" not in raw     # UTF-8 legible, sin escapes
    data = json.loads(raw.decode("utf-8"))
    entry = data["recent_queries"][0]
    assert entry["query_preview"].startswith("¿Qué artículo")
    assert entry["diagnostics"]["truncated"] is True
    assert entry["diagnostics"]["calls"][1]["finish_reason"] == "MAX_TOKENS"
    assert data["last_query"]["diagnostics"]["verification_reasons"] == ["DIG-00_JSON"]
    # Contadores sin cambios respecto al comportamiento anterior
    assert data["total_queries"] == 1 and data["total_completion_tokens"] == 4096


def test_diagnostics_failure_never_blocks_recording(tmp_path):
    tracker = UsageTracker(filepath=str(tmp_path / "m.json"))
    bad = {"llm_meta": {"calls": [{"secs": "no-numero"}]}}
    record_user_query(tracker, "consulta", bad)
    entry = tracker._data["recent_queries"][0]
    assert entry["diagnostics"] == {"error": "ValueError"}
    assert tracker._data["total_queries"] == 1
