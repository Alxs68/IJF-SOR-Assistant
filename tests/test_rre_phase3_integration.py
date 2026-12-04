import pytest
import os
from src.rre_engine import ReasoningRetrievalEngine


def test_rre_phase3_default_flags_off():
    rre = ReasoningRetrievalEngine()
    assert rre.enable_semantic_ranker is False
    assert rre.enable_referee_disambiguation is False
    assert rre.enable_ood_detector is False


def test_rre_phase3_tc04_ranking():
    rre = ReasoningRetrievalEngine(enable_semantic_ranker=True)
    res = rre.retrieve("Tori proyecta a Uke aplicando una técnica con fuerza y velocidad, pero Uke cae sobre un costado con el cuerpo perpendicular al tatami. ¿Qué puntuación corresponde?")
    assert res["status"] == "SUCCESS"
    assert len(res["evidence"]) > 0
    top_hit = res["evidence"][0]
    assert top_hit["article_id"] == "Article 15"
    assert top_hit["page"] in (168, 169)


def test_rre_phase3_tc15_disambiguation():
    rre = ReasoningRetrievalEngine(enable_referee_disambiguation=True)
    res = rre.retrieve("¿Cuándo se marca mate?")
    assert res["status"] == "SUCCESS"
    assert len(res["evidence"]) > 0
    top_hit = res["evidence"][0]
    assert top_hit["article_id"] == "Article 11"
    assert top_hit["page"] in (160, 161)


def test_rre_phase3_tc16_ood_abstention():
    rre = ReasoningRetrievalEngine(enable_ood_detector=True)
    res = rre.retrieve("¿Cuál es la sanción por una falta personal y tiro libre en básquetbol?")
    assert res["status"] == "ABSTAIN"
    assert res["reason"] == "OUT_OF_DOMAIN"


def test_rre_phase3_tc17_ood_abstention():
    rre = ReasoningRetrievalEngine(enable_ood_detector=True)
    res = rre.retrieve("¿Cómo se calcula la tasa de interés compuesto anual en finanzas?")
    assert res["status"] == "ABSTAIN"
    assert res["reason"] == "OUT_OF_DOMAIN"


def test_rre_seated_landing_retrieves_yuko_article(monkeypatch):
    """El SOR 2026 valora como yuko la caida sobre los gluteos ("Landing on both buttocks"): una consulta sobre caer
    sentado (en ingles tecnico o en espanol) debe traer el articulo de waza-ari/yuko, no solo el de ippon.
    Con los interruptores RRE de produccion (docker-compose.yml)."""
    for k, v in {"RRE_ENABLE_SCOPE_PREFERENCE": "0", "RRE_CHANNEL_CHAMPIONS": "1", "RRE_UNIT_RETRIEVAL": "0"}.items():
        monkeypatch.setenv(k, v)
    from src.domain_lexicon import SPANISH_TO_ENGLISH_SYNONYMS as S
    assert "buttock" in S["sentado"].split() and "buttock" in S["sitting"].split()
    rre = ReasoningRetrievalEngine(enable_semantic_ranker=True, enable_referee_disambiguation=True,
                                   enable_ood_detector=True)
    for query, domain in (
            ("Must a score be awarded when a competitor performs a throw and uke lands sitting in the safety area?",
             "¿Debe otorgarse puntuación cuando un competidor realiza un lanzamiento y uke cae sentado en la zona de seguridad?"),
            ("uke lands sitting score", "¿qué puntuación corresponde si uke cae sentado?")):
        res = rre.retrieve(query, top_k=3, domain_query=domain)
        texts = [rre.passages_by_id[e["passage_id"]]["text_original"].lower() for e in res["evidence"]]
        assert any("buttock" in t and "yuko" in t for t in texts), query
