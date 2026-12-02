"""Pruebas de regresion para acciones prohibidas de contacto con la cara (Art. 18, Apendice D).

Verifica que consultas sobre colocar/apoyar la mano, brazo, pie o pierna directamente sobre
la cara del oponente (incluyendo en ne-waza / escape de osaekomi) NO disparen falsos
positivos de abstencion OOD, recuperen el Articulo 18.1 / 18.1.2 (Shido) en Top-5 y
mantengan intacta la abstencion real para consultas fuera de dominio (OOD).
"""

from __future__ import annotations

import hashlib
import json
import os
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
for _p in (ROOT, ROOT / "src"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from corpus_config import get_active_corpus_config  # noqa: E402
from llm_provider import MultiProviderLLMManager  # noqa: E402
from rag_engine import RagEngine  # noqa: E402

P178_ID = "SOR-2026-08-P178-S194"  # Article 18.1.2 #6: hand, arm, foot, or leg directly on face
P176_ID = "SOR-2026-08-P176-S192"  # Article 18.1: forceful hand on face in Osaekomi to escape


@pytest.fixture(scope="module")
def engine():
    llm_mgr = MultiProviderLLMManager(gemini_api_key=None, groq_api_key=None)
    return RagEngine(str(ROOT), llm_manager=llm_mgr)


@pytest.mark.parametrize(
    "query",
    [
        "colocar la mano en la cara del otro competidor para escapar a una inmovilización",
        "apoyar la mano directamente sobre la cara del oponente en ne-waza",
        "poner la mano, brazo, pie o pierna directamente sobre la cara del rival",
        "colocar la mano en la cara del rival",
        "putting hand on opponent face to escape osaekomi",
        "put hand arm foot or leg directly on opponent face",
    ],
)
def test_face_contact_queries_do_not_abstain_and_retrieve_article_18(engine, query: str):
    res = engine.rre.retrieve(query, top_k=5, expand_graph=True)
    assert res["status"] == "SUCCESS", f"Falso positivo de abstencion para {query!r}: {res.get('reason')}"
    top_ids = [ev["passage_id"] for ev in res["evidence"]]
    assert P178_ID in top_ids, f"{P178_ID} (Art. 18.1.2) no aparece en Top-5 para {query!r}: {top_ids}"


def test_osaekomi_escape_face_query_also_retrieves_art_18_1_exception(engine):
    res = engine.rre.retrieve("putting hand on opponent face to escape osaekomi", top_k=5, expand_graph=True)
    assert res["status"] == "SUCCESS"
    top_ids = [ev["passage_id"] for ev in res["evidence"]]
    assert P178_ID in top_ids
    assert P176_ID in top_ids, f"{P176_ID} (Art. 18.1 escape Osaekomi) debe aparecer en Top-5: {top_ids}"


def test_ada_end_to_end_cites_article_18_shido_without_abstaining(engine, monkeypatch):
    """Prueba E2E en ADA con LLM simulado: sin llamadas externas, verifica contexto, DIG y cita Art. 18."""
    query = "colocar la mano en la cara del otro competidor para escapar a una inmovilización"
    ada = engine.ada

    captured_prompts: list[str] = []

    def _fake_translate(q: str) -> str:
        return "putting hand on opponent face to escape osaekomi"

    def _fake_call_llm(prompt: str):
        captured_prompts.append(prompt)
        payload = {
            "summary": (
                "Colocar la mano directamente sobre la cara del oponente es una acción prohibida "
                "sancionada con Shido según el Artículo 18.1.2, apartado 6 [SOR-2026-08-P178-S194]; "
                "además, si se realiza con fuerza de manera antideportiva para escapar de una "
                "inmovilización (Osaekomi), puede sancionarse con Hansoku-make [SOR-2026-08-P176-S192]."
            ),
            "normative_basis": (
                "Apéndice D, Artículo 18.1.2 (apartado 6, pág. 178) [SOR-2026-08-P178-S194] y "
                "Artículo 18.1 (pág. 176) [SOR-2026-08-P176-S192]."
            ),
            "citations": [P178_ID, P176_ID],
            "conditions_and_exceptions": (
                "Si uke coloca la mano con fuerza en la cara de tori para escapar de Osaekomi de forma "
                "antideportiva, la infracción de Shido puede evaluarse como Hansoku-make [SOR-2026-08-P176-S192]."
            ),
            "extended_analysis": "No aplica",
            "limitations": "Ninguna",
            "answerability": "RESPALDADA",
            "evidence_quotes": [
                {
                    "passage_id": P178_ID,
                    "quote": "Article 18 .1 .2 Shido for an Illegal Move\n6. To put a hand, arm, foot, or leg directly on the opponent’s face.",
                    "supports": "Shido por colocar la mano directamente sobre la cara del oponente.",
                },
                {
                    "passage_id": P176_ID,
                    "quote": "Shido infringements can be evaluated as hansoku-make if done in an obvious anti-\nsporting manner that is not fair play (e.g., if one athlete stamps on the foot of his opponent \nto throw him more than once, or just to block like crossing fingers to avoid the grip or uke, \nin an “Osaekomi!” situation, puts his hand forcefully on the face of tori to escape).",
                    "supports": "Evaluación como Hansoku-make si se hace con fuerza de manera antideportiva.",
                },
            ],
            "evidence_conflicts": [],
        }
        return json.dumps(payload, ensure_ascii=False), {
            "successful_provider": "MockLLM",
            "successful_model": "mock-test",
            "token_usage": {"prompt_tokens": 100, "completion_tokens": 80, "total_tokens": 180},
        }

    monkeypatch.setattr(ada, "_translate_to_technical_english", _fake_translate)
    monkeypatch.setattr(ada, "_call_llm", _fake_call_llm)

    result = ada.analyze_situation(query, top_k=5)
    assert result["status"] == "SUCCESS", f"ADA se abstuvo indebidamente: {result.get('structured_answer')}"
    assert captured_prompts and P178_ID in captured_prompts[0]
    assert P176_ID in captured_prompts[0]

    struct = result["structured_answer"]
    assert "shido" in struct["summary"].lower()
    cited_ids = [
        c["passage_id"] if isinstance(c, dict) else str(c)
        for c in struct.get("citations", [])
    ]
    assert any(P178_ID in cid for cid in cited_ids), f"Debe citar {P178_ID}: {cited_ids}"


@pytest.mark.parametrize(
    "ood_query",
    [
        "cuantos puntos vale un tiro libre y un triple en la NBA",
        "que pasa si toco la pelota con la mano dentro del area en futbol",
        "que pasa si doy un golpe en la cara en boxeo",
        "cual es el salario mensual de un arbitro de judo",
    ],
)
def test_real_ood_queries_still_abstain(engine, ood_query: str):
    res = engine.rre.retrieve(ood_query, top_k=5, expand_graph=True)
    assert res["status"] == "ABSTAIN", f"Fallo de abstencion OOD para {ood_query!r}"
    assert res.get("reason") == "OUT_OF_DOMAIN"


def test_official_corpus_and_pdf_hash_remain_invariant():
    cfg = get_active_corpus_config()
    assert cfg["source_sha256"].upper() == "9426B10D11C21A4CB9EB23150C2C4FC95BFCD463511E66BA451D2CFF005AE620"
    corpus_path = ROOT / cfg["passages_file"]
    corpus_sha = hashlib.sha256(corpus_path.read_bytes()).hexdigest()
    assert corpus_sha == "7d4634288997404278e26a5885e5eeedfa707742072b9fa4178e3f56ccc1167b"
