"""Regresion fix/engine-waza-ari-citations: subcompuestos con guion en DIG-07 y pildoras de citas sin repetir.

Sin red ni corpus: DecisionIntegrityGate sin pasajes y citas sinteticas.
"""

from __future__ import annotations

import os
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
for _p in (ROOT, os.path.join(ROOT, "src")):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import citation_render as C  # noqa: E402
import decision_integrity as D  # noqa: E402

support_terms = D.DecisionIntegrityGate.support_terms


@pytest.fixture
def v3_on(monkeypatch):
    monkeypatch.setattr(D, "FIX_HYPHEN_TERMS", True)


@pytest.fixture
def v3_off(monkeypatch):
    monkeypatch.setattr(D, "FIX_HYPHEN_TERMS", False)


def _gate_with_distinctive(*terms):
    gate = D.DecisionIntegrityGate()
    gate.distinctive = set(terms)
    return gate


# --- DIG-07: subcompuestos contiguos ------------------------------------------------------------------------------

def test_compound_quote_supports_contiguous_subcompounds(v3_on):
    terms = support_terms("Waza-ari-awasete-ippon applies when a contestant scores", "", "")
    assert {"waza-ari", "awasete-ippon", "ari-awasete", "waza-ari-awasete"} <= terms
    gate = _gate_with_distinctive("waza-ari", "ippon")
    assert gate._unsupported("Dos waza-ari equivalen a ippon (waza-ari-awasete-ippon).", [], terms) == ([], [])


def test_subcompound_quote_does_not_support_longer_compound(v3_on):
    terms = support_terms("The contestant scores waza-ari.", "", "")
    assert "waza-ari-awasete-ippon" not in terms and "awasete-ippon" not in terms
    gate = _gate_with_distinctive("waza-ari-awasete-ippon")
    assert gate._unsupported("Se otorga waza-ari-awasete-ippon.", [], terms)[1] == ["waza-ari-awasete-ippon"]


@pytest.mark.parametrize("quote", ["The score is ippon.", "Ippon-seoi-nage is a throwing technique."])
def test_ippon_never_supports_waza_ari(v3_on, quote):
    terms = support_terms(quote, "", "")
    assert "waza-ari" not in terms
    gate = _gate_with_distinctive("waza-ari", "ippon", "ippon-seoi-nage")
    assert gate._unsupported("La accion vale waza-ari.", [], terms)[1] == ["waza-ari"]


def test_hyphen_parts_still_support_loose_term(v3_on):
    assert "waza" in support_terms("Kansetsu-waza is permitted.", "", "")


def test_without_dig_v3_behaviour_is_unchanged(v3_off):
    terms = support_terms("Waza-ari-awasete-ippon applies; kansetsu-waza is permitted.", "", "")
    assert "waza-ari" not in terms and "awasete-ippon" not in terms and "waza" not in terms
    assert {"waza-ari-awasete-ippon", "kansetsu-waza"} <= terms


def test_hyphen_subcompounds_ignore_empty_parts():
    assert D.hyphen_subcompounds({"waza-", "-ari", "a--b"}) == set()
    assert D.hyphen_subcompounds({"waza-ari"}) == set()          # el termino entero no se repite
    assert D.hyphen_subcompounds({"a-b-c"}) == {"a-b", "b-c"}


# --- Pildoras: clave canonica y rangos de paginas -----------------------------------------------------------------

def _cit(n, article_id, page, **extra):
    return dict({"passage_id": f"SOR-2026-08-P{page:03d}-S{n:03d}", "article_id": article_id,
                 "page_number": page}, **extra)


def test_bare_and_prefixed_article_on_same_page_is_one_pill():
    pills = C.build_citation_pills([_cit(1, "15", 168), _cit(2, "Article 15", 168)])
    assert [p["text"] for p in pills] == ["📍 Art. 15 · Pág. 168"]


def test_distinct_incisos_stay_separate():
    pills = C.build_citation_pills([_cit(1, "2.7.1", 45), _cit(2, "2.7.2", 46)])
    assert [p["text"] for p in pills] == ["📍 2.7.1 · Pág. 45", "📍 2.7.2 · Pág. 46"]


def test_contiguous_pages_merge_and_gap_does_not():
    pills = C.build_citation_pills([_cit(1, "Art. 2.7.1", 42), _cit(2, "2.7.1", 43)])
    assert [p["text"] for p in pills] == ["📍 Art. 2.7.1 · Págs. 42–43"]
    assert pills[0]["pages"] == [42, 43] and pills[0]["url"].endswith("#page=42")
    bare_first = C.build_citation_pills([_cit(1, "2.7.1", 42), _cit(2, "Article 2.7.1", 43)])
    assert [p["text"] for p in bare_first] == ["📍 Art. 2.7.1 · Págs. 42–43"]
    gap = C.build_citation_pills([_cit(1, "Art. 2.7.1", 42), _cit(2, "Art. 2.7.1", 44)])
    assert [p["text"] for p in gap] == ["📍 Art. 2.7.1 · Pág. 42", "📍 Art. 2.7.1 · Pág. 44"]


def test_three_contiguous_pages_and_order_preserved():
    pills = C.build_citation_pills([_cit(9, "Art. 6", 152), _cit(3, "Art. 3.5", 59), _cit(1, "Art. 3.5", 57),
                                    _cit(2, "Art. 3.5", 58)], lang="en")
    assert [p["text"] for p in pills] == ["📍 Art. 6 · Page 152", "📍 Art. 3.5 · Pages 57–59"]


def test_general_label_never_merges():
    pills = C.build_citation_pills([_cit(1, "GENERAL", 155), _cit(2, "GENERAL", 156)])
    assert [p["text"] for p in pills] == ["📍 GENERAL · Pág. 155", "📍 GENERAL · Pág. 156"]


def test_different_source_never_merges():
    host = next(iter(C.SOR_PDF_HOSTS))   # solo hosts de la lista blanca conservan su PDF (si no, el SOR oficial)
    pills = C.build_citation_pills([_cit(1, "Art. 15", 168, source_url=f"https://{host}/a/sor.pdf"),
                                    _cit(2, "Art. 15", 169, source_url=f"https://{host}/b/sor.pdf")])
    assert [p["text"] for p in pills] == ["📍 Art. 15 · Pág. 168", "📍 Art. 15 · Pág. 169"]


def test_resolve_citation_pills_keeps_merged_range():
    traz = [{"id_conocimiento": "SOR-2026-08-P042-S001", "article_id": "Article 2.7.1", "pdf_page_index": 42},
            {"id_conocimiento": "SOR-2026-08-P043-S001", "article_id": "2.7.1", "pdf_page_index": 43}]
    pills = C.resolve_citation_pills(["SOR-2026-08-P042-S001", "SOR-2026-08-P043-S001"], trazabilidad=traz)
    assert [p["text"] for p in pills] == ["📍 Art. 2.7.1 · Págs. 42–43"]
