"""F6 - concurrencia del asistente (ADA) y del gestor LLM compartidos entre consultas (cache de Streamlit).

Antes, el enrutado analitico multi-evento mutaba el gestor compartido (llm_manager.gemini_model / fallback_policy) y
el propio asistente (_active_analytical_routing, _llm_deadline) mientras duraba la cascada: una consulta simple que
coincidia en el tiempo podia salir por el modelo analitico (o al reves) y heredar el plazo de otra consulta.
Ahora el modelo de la tarea, la politica, el plazo y el prompt compactado del nivel de pago viajan con cada llamada.
Sin red: cliente Gemini simulado.
"""
import os
import sys
import threading
from concurrent.futures import ThreadPoolExecutor

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [ROOT, os.path.join(ROOT, "src")]
for _k in ("GEMINI_API_KEY", "GEMINI_API_KEY_FREE", "GEMINI_API_KEY_PAID", "GOOGLE_API_KEY", "GROQ_API_KEY"):
    os.environ[_k] = ""

import llm_provider as L  # noqa: E402
import ada_assistant as A  # noqa: E402
from ada_assistant import ArbitrationDecisionAssistant  # noqa: E402

BASE = "gemini-flash-lite-latest"
SYNTHESIS = L.task_model(L.TASK_SYNTHESIS)   # modelo de la tarea M3 (analisis)
ANALYSIS_PROMPT = 'Contrato JSON con "evidence_quotes". Consulta: {}'


def _manager():
    return L.MultiProviderLLMManager(primary_provider="Gemini", fallback_policy="automatic",
                                     gemini_api_key="k-test", groq_api_key=None, gemini_model=BASE,
                                     gemini_paid_api_key="")


def _ada(mgr):
    ada = ArbitrationDecisionAssistant.__new__(ArbitrationDecisionAssistant)
    ada.llm_manager = mgr
    return ada


@pytest.fixture
def fake_gemini(monkeypatch):
    """Cliente Gemini simulado: responde con el modelo que REALMENTE uso la llamada y registra el estado del gestor
    compartido en ese instante. 'hold' retiene las llamadas analiticas hasta que pasan las simples."""
    state = {"seen": [], "mgr": None, "hold": None, "lock": threading.Lock()}

    def generate(self, prompt, system_prompt=None, json_mode=False, json_schema=False, timeout=None, **_kw):
        mgr = state["mgr"]
        with state["lock"]:
            state["seen"].append({"model": self.model, "prompt": prompt, "timeout": timeout,
                                  "mgr_model": mgr.gemini_model, "mgr_policy": mgr.fallback_policy})
        if state["hold"] is not None and self.model != BASE:
            state["hold"].wait(timeout=5)
        self.last_finish_reason = "STOP"
        self.last_usage = {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2}
        return f"model={self.model}"

    monkeypatch.setattr(L.GeminiClient, "generate", generate)
    return state


def test_generate_with_fallback_uses_per_call_model_and_policy_without_mutating(fake_gemini):
    mgr = _manager()
    fake_gemini["mgr"] = mgr
    text, meta = mgr.generate_with_fallback("q", gemini_model=SYNTHESIS, fallback_policy="manual")
    assert text == f"model={SYNTHESIS}" and meta["successful_model"] == SYNTHESIS
    assert meta["fallback_policy"] == "manual" and meta["attempted_providers"] == ["Gemini"]
    assert (mgr.gemini_model, mgr.fallback_policy) == (BASE, "automatic")
    assert fake_gemini["seen"][-1]["mgr_model"] == BASE           # ni siquiera durante la llamada
    text, meta = mgr.generate_with_fallback("q")
    assert text == f"model={BASE}" and meta["fallback_policy"] == "automatic"


def test_concurrent_simple_query_is_not_routed_by_a_running_analysis_call(fake_gemini):
    """Dos llamadas de analisis (tarea M3) quedan retenidas mientras se resuelven traducciones en paralelo sobre el
    MISMO asistente y gestor: cada una usa el modelo de su tarea y el gestor no cambia."""
    mgr = _manager()
    ada = _ada(mgr)
    fake_gemini["mgr"] = mgr
    fake_gemini["hold"] = threading.Event()

    with ThreadPoolExecutor(max_workers=6) as pool:
        analysis = [pool.submit(ada._call_llm, ANALYSIS_PROMPT.format(i)) for i in range(2)]
        simple = [pool.submit(ada._call_llm, f"simple {i}") for i in range(4)]
        simple_out = [f.result(timeout=10) for f in simple]          # se resuelven con los analisis retenidos
        fake_gemini["hold"].set()
        analysis_out = [f.result(timeout=10) for f in analysis]

    for text, meta in simple_out:
        assert text == f"model={BASE}" and meta["task"] is None
    for text, meta in analysis_out:
        assert text == f"model={SYNTHESIS}" and meta["task"] == L.TASK_SYNTHESIS and meta["tier"] == L.TIER_GEMINI_FREE
    assert all(s["mgr_model"] == BASE and s["mgr_policy"] == "automatic" for s in fake_gemini["seen"])
    assert {s["model"] for s in fake_gemini["seen"] if s["prompt"].startswith("simple")} == {BASE}
    assert not hasattr(ada, "_active_analytical_routing") and not hasattr(ada, "_llm_deadline")


def test_paid_prompt_context_is_per_thread(monkeypatch):
    """analyze_situation deja el prompt compactado del nivel de pago en un ContextVar: no se filtra a otro hilo que
    use el mismo asistente."""
    mgr = _manager()
    ada = _ada(mgr)
    seen = {}

    def _gen(prompt, **kw):
        seen[prompt] = kw.get("paid_prompt")
        return "ok", {}
    monkeypatch.setattr(mgr, "generate_with_fallback", _gen)
    monkeypatch.delenv("LLM_JSON_MODE", raising=False)
    inside, done = threading.Event(), threading.Event()

    def with_paid_prompt():
        token = A._PAID_PROMPT.set("compactado")                     # como analyze_situation con muchos pasajes
        try:
            inside.set()
            done.wait(timeout=5)                                    # sigue "en curso" mientras el otro hilo consulta
            ada._call_llm(ANALYSIS_PROMPT.format("A"))
        finally:
            A._PAID_PROMPT.reset(token)

    t = threading.Thread(target=with_paid_prompt)
    t.start()
    inside.wait(timeout=5)
    ada._call_llm(ANALYSIS_PROMPT.format("B"))                       # otro hilo: contexto propio, sin compactar
    done.set()
    t.join(timeout=10)
    assert seen == {ANALYSIS_PROMPT.format("A"): "compactado", ANALYSIS_PROMPT.format("B"): None}
    assert A._PAID_PROMPT.get() is None


def test_concurrent_analysis_calls_keep_their_own_deadline(fake_gemini, monkeypatch):
    """Cada llamada de analisis calcula su plazo global como variable local: dos consultas simultaneas no se
    reinician ni se anulan el plazo entre si (antes era self._llm_deadline, que la primera en terminar ponia a None)."""
    monkeypatch.setenv("LLM_QUERY_BUDGET_SECS", "60")
    monkeypatch.delenv("LLM_JSON_MODE", raising=False)
    mgr = _manager()
    ada = _ada(mgr)
    fake_gemini["mgr"] = mgr
    barrier = threading.Barrier(4)

    def call(i):
        barrier.wait(timeout=5)
        return ada._call_llm(ANALYSIS_PROMPT.format(i))

    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(call, range(4)))
    assert [r[0] for r in results] == [f"model={SYNTHESIS}"] * 4
    analysis = [s for s in fake_gemini["seen"] if "evidence_quotes" in s["prompt"]]
    assert len(analysis) == 4 and all(s["timeout"] is not None and s["timeout"] > 0 for s in analysis)
    assert not hasattr(ada, "_llm_deadline")
