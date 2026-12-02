"""Pruebas unitarias y de integracion para descomposicion dinamica de consultas multi-evento.

Verifica que:
1. El detector, el descompositor, la fusion balanceada Round-Robin/RRF y el prompt metodologico
   de estados son 100 % estructurales y genericos (cero reglas, articulos, segundos o puntajes
   del SOR hardcodeados en su codigo fuente).
2. Las consultas simples siguen exactamente el flujo actual sin activar multi-evento ni anadir
   latencia ni sobrecosto.
3. Tres escenarios narrativos complejos distintos activan la descomposicion dinamica, fusionan
   evidencia balanceada de multiples sub-consultas en un unico EvidenceBundle certificado e
   inyectan la instruccion metodologica de evaluacion por estados en el prompt del LLM.
4. Las narrativas largas fuera de dominio (OOD) siguen absteniendose sin llamar al LLM.
"""

from __future__ import annotations

import inspect
import json
import re
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
for _p in (ROOT, ROOT / "src"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from ada_assistant import ArbitrationDecisionAssistant  # noqa: E402
from llm_provider import MultiProviderLLMManager  # noqa: E402
from rag_engine import RagEngine  # noqa: E402
from rre_engine import ReasoningRetrievalEngine  # noqa: E402


@pytest.fixture(scope="module")
def engine():
    llm_mgr = MultiProviderLLMManager(gemini_api_key=None, groq_api_key=None)
    return RagEngine(str(ROOT), llm_manager=llm_mgr)


# ---------------------------------------------------------------------------
# 1. Garantia estructural: cero reglas del SOR hardcodeadas en codigo nuevo
# ---------------------------------------------------------------------------


def test_multi_event_source_code_contains_no_hardcoded_sor_rules():
    """Ningun articulo, puntaje, segundo ni pasaje fijo del SOR puede estar hardcodeado en la capa multi-evento."""
    components = [
        ArbitrationDecisionAssistant._is_closing_question_only,
        ArbitrationDecisionAssistant._split_long_segment_adaptively,
        ArbitrationDecisionAssistant._extract_situational_clauses,
        ArbitrationDecisionAssistant._detect_multi_event_query,
        ArbitrationDecisionAssistant._decompose_multi_event_query,
        ArbitrationDecisionAssistant._multi_event_methodology_prompt,
        ReasoningRetrievalEngine.retrieve_multi_event,
    ]
    forbidden_patterns = [
        r"SOR-2026-08-P\d+",
        r"\bArt(?:icle|\.|iculo)\s*\d+",
        r"\b(?:ippon|waza-ari|yuko|shido|hansoku-make|osaekomi|toketa|matte|hajime)\b",
        r"\b(?:10|15|20)\s*(?:segundos|seconds|sec)\b",
    ]
    for fn in components:
        src = inspect.getsource(fn)
        for pat in forbidden_patterns:
            assert not re.search(pat, src, re.IGNORECASE), (
                f"Se detecto referencia normativa hardcodeada ({pat}) en {fn.__qualname__}"
            )


# ---------------------------------------------------------------------------
# 2. Consultas simples: cero activacion multi-evento y cero sobrecosto
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "simple_query",
    [
        "¿Cuántos shidos llevan a hansoku-make?",
        "duración del combate senior",
        "un competidor que esta siendo inmovilizado pone la mano sobre la cara del otro competidor para escapar, que debe hacer el arbitro?",
        "¿Cuáles son las medidas oficiales del área de combate y el área de seguridad del tatami?",
        "what happens when a cadet defends with the head?",
    ],
)
def test_simple_queries_do_not_trigger_multi_event_and_keep_fast_path(engine, monkeypatch, simple_query: str):
    ada = engine.ada
    info = ada._detect_multi_event_query(simple_query)
    assert info["is_multi_event"] is False, f"Falso positivo multi-evento en consulta simple: {simple_query!r}"

    multi_called = []

    def _spy_multi(*args, **kwargs):
        multi_called.append((args, kwargs))
        raise AssertionError("retrieve_multi_event NO debe invocarse en consultas simples")

    captured_prompts: list[str] = []

    def _fake_llm(prompt: str):
        if "Query to translate:" in prompt:
            return None, {}
        captured_prompts.append(prompt)
        return json.dumps({"summary": "test", "answerability": "EVIDENCIA_INSUFICIENTE"}), {
            "successful_provider": "Mock"
        }

    monkeypatch.setattr(ada.rre, "retrieve_multi_event", _spy_multi)
    monkeypatch.setattr(ada, "_call_llm", _fake_llm)

    res = ada.analyze_situation(simple_query, top_k=5)
    assert not multi_called
    assert (res.get("multi_event") or {}).get("enabled") is False
    assert len(res.get("evidence") or []) <= 5
    if captured_prompts:
        assert "METODOLOGÍA OBLIGATORIA DE EVALUACIÓN SECUENCIAL POR ESTADOS" not in captured_prompts[0]


# ---------------------------------------------------------------------------
# 3. Tres escenarios narrativos complejos multi-evento (descomposicion + fusion)
# ---------------------------------------------------------------------------


COMPLEX_SCENARIOS = [
    pytest.param(
        (
            "Un competidor blanco ya tiene un waza-ari en el marcador. Faltando 10 segundos para "
            "terminar el combate, inicia un osaekomi dentro del área de combate, luego ambos "
            "competidores se desplazan fuera del área de combate hacia la zona de seguridad mientras "
            "suena la señal de fin de tiempo, y finalmente el inmovilizado intenta escapar antes de "
            "cumplir el tiempo máximo. ¿Qué debe decidir el árbitro?"
        ),
        id="escenario_area_y_limite_tiempo",
    ),
    pytest.param(
        (
            "Un competidor azul ya acumula dos shidos por pasividad durante el combate. Luego realiza "
            "un agarre ilegal metiendo los dedos dentro de la bocamanga del rival, después intenta un "
            "ataque de cabeza prohibido en tachi-waza y posteriormente el oponente cae sobre el costado "
            "al borde del tatami. ¿Cómo debe evaluar el árbitro las sanciones y el resultado?"
        ),
        id="escenario_sanciones_progresivas_y_tecnica",
    ),
    pytest.param(
        (
            "Durante un combate de adultos, el competidor blanco sufre un corte con sangrado leve y el "
            "árbitro llama al médico para detener la hemorragia por primera vez. Después de reanudar el "
            "combate, vuelve a sangrar en la misma zona y solicita una segunda atención médica; "
            "finalmente en la tercera ocasión el médico interviene nuevamente. ¿Qué establece el "
            "reglamento para continuar o finalizar el combate?"
        ),
        id="escenario_atencion_medica_y_reanudacion",
    ),
]


@pytest.mark.parametrize("narrative_query", COMPLEX_SCENARIOS)
def test_complex_multi_event_scenarios_decompose_merge_and_inject_state_prompt(
    engine, monkeypatch, narrative_query: str
):
    ada = engine.ada

    # 1. Detector estructural y descomposicion dinamica
    detect_info = ada._detect_multi_event_query(narrative_query)
    assert detect_info["is_multi_event"] is True
    sub_queries = ada._decompose_multi_event_query(narrative_query, max_subqueries=4)
    assert 2 <= len(sub_queries) <= 4
    assert all(not ada._is_closing_question_only(sq) for sq in sub_queries)

    # 2. Ejecucion en ADA con LLM mockeado (sin llamadas externas)
    captured_prompts: list[str] = []

    def _fake_llm(prompt: str):
        if "Query to translate:" in prompt:
            return None, {}
        captured_prompts.append(prompt)
        return json.dumps({"summary": "test", "answerability": "EVIDENCIA_INSUFICIENTE"}), {
            "successful_provider": "Mock"
        }

    monkeypatch.setattr(ada, "_call_llm", _fake_llm)
    res = ada.analyze_situation(narrative_query, top_k=5)

    # 3. Verificar activacion multi-evento, EvidenceBundle certificado y cobertura multi-subconsulta
    me = res.get("multi_event") or {}
    assert me.get("enabled") is True
    assert len(me.get("sub_queries") or []) >= 2

    evidence = res.get("evidence") or []
    assert 5 < len(evidence) <= 9, f"El cupo dinamico multi-evento debe ampliarse (>5 y <=9), obtenido: {len(evidence)}"

    # Sin duplicados en passage_id
    pids = [ev["passage_id"] for ev in evidence]
    assert len(pids) == len(set(pids)), f"Evidencias duplicadas en fusion multi-evento: {pids}"

    # Evidencia proveniente de al menos 2 sub-consultas atomicas distintas
    distinct_sub_sources = {s for ev in evidence for s in (ev.get("matched_subqueries") or [])}
    assert len(distinct_sub_sources) >= 2, (
        f"El EvidenceBundle debe combinar pasajes de varias sub-consultas distintas; fuentes={distinct_sub_sources}"
    )

    # Todos los pasajes del bundle certificado deben reflejar la evidencia fusionada
    bundle = res.get("certified_bundle") or {}
    primary_bundle_ids = {item["evidence_id"] for item in bundle.get("primary_normative_evidence") or []}
    assert set(pids).issubset(primary_bundle_ids)

    # 4. Prompt enviado al LLM incluye metodologia de evaluacion por estados y pasajes de varias sub-consultas
    assert captured_prompts
    prompt = captured_prompts[0]
    assert "METODOLOGÍA OBLIGATORIA DE EVALUACIÓN SECUENCIAL POR ESTADOS" in prompt
    for pid in pids:
        assert pid in prompt


# ---------------------------------------------------------------------------
# 4. Prueba unitaria de fusion balanceada Round-Robin + RRF en RRE
# ---------------------------------------------------------------------------


def test_rre_retrieve_multi_event_round_robin_rrf_deduplication(engine, monkeypatch):
    rre = engine.rre

    def _mk_ev(pid: str, text: str, score: float = 0.2):
        return {
            "passage_id": pid,
            "title": pid,
            "article_id": "X",
            "page": 1,
            "score": score,
            "source_url": "https://example.invalid#page=1",
            "text_original": text,
            "is_seed": True,
        }

    fake_map = {
        "global": {
            "status": "SUCCESS",
            "evidence": [_mk_ev("P-G1", "global text one unique" * 6), _mk_ev("P-SHARED", "shared rule text" * 6)],
            "related_passages": [_mk_ev("P-REL1", "related text one" * 6)],
            "clause_hits": [{"passage_id": "P-G1", "score": 0.31}],
            "operating_mode": "HYBRID",
            "source_sha256_verified": True,
        },
        "sub_a": {
            "status": "SUCCESS",
            "evidence": [_mk_ev("P-A1", "subquery A primary rule" * 6), _mk_ev("P-SHARED", "shared rule text" * 6)],
            "related_passages": [],
            "clause_hits": [{"passage_id": "P-A1", "score": 0.35}],
            "operating_mode": "HYBRID",
            "source_sha256_verified": True,
        },
        "sub_b": {
            "status": "SUCCESS",
            "evidence": [_mk_ev("P-B1", "subquery B boundary rule" * 6), _mk_ev("P-B2", "subquery B extra" * 6)],
            "related_passages": [_mk_ev("P-REL2", "related text two" * 6)],
            "clause_hits": [{"passage_id": "P-B1", "score": 0.33}],
            "operating_mode": "HYBRID",
            "source_sha256_verified": True,
        },
        "sub_c": {
            "status": "SUCCESS",
            "evidence": [_mk_ev("P-C1", "subquery C timeout rule" * 6), _mk_ev("P-A1", "subquery A primary rule" * 6)],
            "related_passages": [],
            "clause_hits": [],
            "operating_mode": "HYBRID",
            "source_sha256_verified": True,
        },
    }

    monkeypatch.setattr(rre, "retrieve", lambda q, **kwargs: fake_map[q])

    merged = rre.retrieve_multi_event(
        "global",
        sub_queries=["sub_a", "sub_b", "sub_c"],
        top_k=5,
        max_merged_evidence=8,
        sub_top_k=2,
    )
    assert merged["status"] == "SUCCESS"
    pids = [ev["passage_id"] for ev in merged["evidence"]]
    # Round-Robin garantiza que los #1 de cada sub-consulta aparecen al frente sin duplicados
    assert pids[:4] == ["P-A1", "P-B1", "P-C1", "P-G1"]
    assert len(pids) == len(set(pids))
    assert "P-SHARED" in pids
    # Trazabilidad de sub-consultas para pasaje compartido entre sub_a (0) y sub_c (2)
    by_id = {ev["passage_id"]: ev for ev in merged["evidence"]}
    assert by_id["P-A1"]["matched_subqueries"] == [0, 2]
    assert merged["multi_event"]["enabled"] is True


# ---------------------------------------------------------------------------
# 5. Seguridad OOD: narrativas largas fuera de dominio siguen absteniendose
# ---------------------------------------------------------------------------


def test_long_ood_narrative_still_abstains_without_llm_call(engine, monkeypatch):
    ada = engine.ada
    ood_narrative = (
        "Un jugador de fútbol recibe una tarjeta amarilla en el minuto 15 por una falta en el "
        "mediocampo. Luego, en el minuto 60, toca la pelota con la mano dentro del área chica "
        "mientras el portero sale a despejar y después comete fuera de juego antes del pitazo final. "
        "¿Qué debe cobrar el árbitro de fútbol?"
    )
    llm_called = []
    monkeypatch.setattr(ada, "_call_llm", lambda p: (llm_called.append(p), (None, {}))[1])

    res = ada.analyze_situation(ood_narrative, top_k=5)
    assert res["status"] == "ABSTAIN"
    assert res["evidence"] == []
    assert not llm_called


# ---------------------------------------------------------------------------
# 6. Narrativas largas sin puntos: texto corrido con comas vs. dictado por voz
# ---------------------------------------------------------------------------


RUNON_COMMAS_QUERY = (
    "en una competencia blanco va ganando por yuko y cuando llega al final del combate, "
    "azul ya ha iniciado el desequilibrio para una proyeccion, logra lanzar a blanco cayendo sentado, "
    "blanco reacciona inmediatamente atrapando a su rival en una inmovilización por 8 segundos, "
    "en ese momento del escape han llegado afuera del area de combate al area de seguridad pero quien "
    "se escapa inmoviliza y logra sostener por 15 segundos, vuelve y sucede una contra inmovilizacion, "
    "quien se escapa inmoviliza inmediatamente, el arbitro marca osaekomi pero de la mesa le ordenan "
    "detener el combate, por qué detienen el combate y que debe decidirse?"
)
RUNON_VOICE_QUERY = re.sub(r"[,?¿]", "", RUNON_COMMAS_QUERY)


@pytest.mark.parametrize(
    "label,query",
    [
        ("texto_corrido_con_comas", RUNON_COMMAS_QUERY),
        ("dictado_por_voz_sin_puntuacion", RUNON_VOICE_QUERY),
    ],
)
def test_runon_commas_and_voice_narratives_recover_full_normative_evidence_bundle(
    engine, monkeypatch, label: str, query: str
):
    """Tanto una narrativa corrida con comas como su version sin puntuacion (voz) deben subdividirse
    adaptativamente en sub-consultas equilibradas y recuperar en el EvidenceBundle Art. 8 (P153),
    Art. 15h (P172), Art. 7 (P152), Art. 5 (P151), Art. 17 (P174) y Art. 13 (P164)."""
    ada = engine.ada
    captured_prompts: list[str] = []

    def _fake_llm(prompt: str):
        if "Query to translate:" in prompt:
            return None, {}
        captured_prompts.append(prompt)
        return json.dumps({"summary": "test", "answerability": "EVIDENCIA_INSUFICIENTE"}), {
            "successful_provider": "Mock"
        }

    monkeypatch.setattr(ada, "_call_llm", _fake_llm)
    res = ada.analyze_situation(query, top_k=5)

    me = res.get("multi_event") or {}
    assert me.get("enabled") is True
    sub_queries = me.get("sub_queries") or []
    assert 3 <= len(sub_queries) <= 5, f"[{label}] sub-consultas insuficientes: {sub_queries}"
    assert all(len(sq.split()) <= 26 for sq in sub_queries), f"[{label}] sub-consulta demasiado larga: {sub_queries}"

    ev = res.get("evidence") or []
    rel = res.get("related_passages") or []
    all_items = ev + rel
    pages = {it.get("page") for it in all_items}
    full_text = "\n".join((it.get("text_original") or "") for it in all_items)

    # Cobertura completa en el EvidenceBundle certificado
    for pg, desc in [
        (153, "Art. 8 fin de tiempo"),
        (172, "Art. 15h caida sentado"),
        (152, "Art. 7 tiempo osaekomi"),
        (151, "Art. 5 area valida"),
        (174, "Art. 17 osaekomi/seguridad"),
        (164, "Art. 13 cierre/Golden Score/CARE"),
    ]:
        assert pg in pages, f"[{label}] Falto p.{pg} ({desc}) en EvidenceBundle; paginas={sorted(pages)}"

    assert "Article 8 Technique Coinciding with the Time Signal" in full_text
    assert "Landing on one buttock" in full_text
    assert "Article 7 Osaekomi Time" in full_text
    assert "Article 5 Location (Valid Areas)" in full_text
    assert "If uke escapes from osaekomi-waza outside the contest area" in full_text
    assert captured_prompts and "METODOLOGÍA OBLIGATORIA DE EVALUACIÓN SECUENCIAL POR ESTADOS" in captured_prompts[0]


def test_runon_llm_english_translation_also_subdivides_adaptively(engine, monkeypatch):
    """Incluso si el traductor LLM devuelve una traduccion corrida en una sola oracion con comas,
    ADA la subdivide adaptativamente sin comprimir las fases antes de RRE."""
    ada = engine.ada
    runon_en = (
        "in a competition white is winning by yuko and when the end of the contest arrives, "
        "blue has already started unbalancing for a throw, throws white landing on one buttock, "
        "white reacts immediately holding his opponent in osaekomi for 8 seconds, "
        "at the moment of escape they have moved outside the contest area into the safety area but the one "
        "who escapes holds osaekomi for 15 seconds, a counter osaekomi happens immediately, "
        "the referee calls osaekomi but the technical table orders to stop the contest, "
        "why do they stop the contest and what should be decided?"
    )
    captured_prompts: list[str] = []

    monkeypatch.setattr(ada, "_translate_to_technical_english", lambda _q: runon_en)
    monkeypatch.setattr(
        ada,
        "_call_llm",
        lambda prompt: (
            captured_prompts.append(prompt)
            or json.dumps({"summary": "test", "answerability": "EVIDENCIA_INSUFICIENTE"}),
            {"successful_provider": "Mock"},
        ),
    )

    res = ada.analyze_situation(RUNON_COMMAS_QUERY, top_k=5)
    me = res.get("multi_event") or {}
    assert me.get("enabled") is True
    assert 4 <= len(me.get("sub_queries") or []) <= 5
    full_text = "\n".join((it.get("text_original") or "") for it in (res.get("evidence") or []) + (res.get("related_passages") or []))
    assert "Article 8 Technique Coinciding with the Time Signal" in full_text
    assert "Landing on one buttock" in full_text
    assert "Article 7 Osaekomi Time" in full_text
    assert "If uke escapes from osaekomi-waza outside the contest area" in full_text
    assert "4. Golden score period" in full_text
    assert captured_prompts and "METODOLOGÍA OBLIGATORIA DE EVALUACIÓN SECUENCIAL POR ESTADOS" in captured_prompts[0]

