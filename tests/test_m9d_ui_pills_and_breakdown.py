"""Tests del hit M9d: separador Q1..Q7, pildoras SOR siempre visibles, pildoras auxiliares (Guia Arbitral IJF)
y carga multi-documento en el visor PDF integrado, preservando intactos los contratos del backend."""

import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC = os.path.join(ROOT, "src")
if SRC not in sys.path:
    sys.path.insert(0, SRC)
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import citation_render as C

P180 = "SOR-2026-08-P180-S194"
P151 = "SOR-2026-08-P151-S162"


def _app_src():
    with open(os.path.join(ROOT, "app.py"), encoding="utf-8") as fh:
        return fh.read()


def test_q1_verdict_separator_wiring_and_non_empty_guard():
    src = _app_src()
    assert ".sub-answer .verdict-sep" in src
    assert '_sa_sep = \'<span class="verdict-sep"> — </span>\' if _sa_body else ""' in src
    assert "</span>{_sa_sep}{_sa_body}</div>" in src


def test_app_captures_auxiliary_context_without_modifying_backend():
    src = _app_src()
    assert '"auxiliary_context": res.get("auxiliary_context") or _captured_aux' in src
    assert "_capture_ada_aux" in src


def test_resolve_citation_pills_enriches_strings_and_falls_back_to_traceability():
    trazabilidad = [
        {
            "id_conocimiento": P180,
            "article_id": "Art. 15",
            "titulo": "Scoring",
            "pdf_page_index": 180,
            "exact_quote": "Score landing",
        },
        {
            "id_conocimiento": P151,
            "article_id": "",
            "titulo": "",
            "pdf_page_index": 151,
            "contenido_traduccion": "Zona de competición y seguridad.",
        },
    ]
    pills_from_str = C.resolve_citation_pills([P180, P151], trazabilidad=trazabilidad, lang="es")
    assert [p["text"] for p in pills_from_str] == ["📍 Art. 15 · Pág. 180", "📄 Pág. 151"]
    assert [p["page"] for p in pills_from_str] == [180, 151]
    assert pills_from_str[0]["doc_id"] == C.PRIMARY_DOC_ID

    pills_fallback = C.resolve_citation_pills([], trazabilidad=trazabilidad, lang="es")
    assert [p["text"] for p in pills_fallback] == ["📍 Art. 15 · Pág. 180", "📄 Pág. 151"]

    pills_titled = C.resolve_citation_pills([], trazabilidad=[{
        "id_conocimiento": P151, "article_id": "", "titulo": "Competition Area", "pdf_page_index": 151,
    }], lang="es")
    assert [p["text"] for p in pills_titled] == ["📍 Competition Area · Pág. 151"]


def test_build_auxiliary_pills_for_guide_and_manifest_documents():
    aux = [
        {
            "passage_id": "EXPLANATORY_GUIDE::P0016",
            "doc_id": "EXPLANATORY_GUIDE",
            "authority_level": 2,
            "document_title": "Explanatory Guide",
            "heading": "Bridge & Landing",
            "pages": [16],
            "has_diagram": True,
            "quoted": True,
        },
        {
            "passage_id": "CODE_OF_ETHICS_2023_02_27::P0004",
            "doc_id": "CODE_OF_ETHICS_2023_02_27",
            "authority_level": 3,
            "document_title": "Code of Ethics",
            "heading": "Integrity",
            "pages": [4],
            "has_diagram": False,
            "quoted": False,
        },
    ]
    pills_es = C.build_auxiliary_pills(aux, lang="es", root=ROOT)
    assert len(pills_es) == 1
    assert pills_es[0]["text"] == "📘 Guía Arbitral IJF · Pág. 16"
    assert pills_es[0]["doc_id"] == "EXPLANATORY_GUIDE"
    assert pills_es[0]["is_auxiliary"] is True
    assert os.path.isfile(pills_es[0]["doc_path"])
    assert os.path.basename(pills_es[0]["doc_path"]) == "IJF_Explanatory_Guide_Judo_Referee.pdf"

    pills_en = C.build_auxiliary_pills(aux[:1], lang="en", root=ROOT)
    assert pills_en[0]["text"] == "📘 IJF Referee Guide · Page 16"

    unquoted = [dict(aux[0], quoted=False)]
    assert C.build_auxiliary_pills(unquoted, lang="es", root=ROOT, cited_text="") == []
    cited_pills = C.build_auxiliary_pills(
        unquoted,
        lang="es",
        root=ROOT,
        cited_text="Según la Guía Explicativa IJF, pág. 16, el aterrizaje determina el puntaje.",
    )
    assert [p["text"] for p in cited_pills] == ["📘 Guía Arbitral IJF · Pág. 16"]


def test_streamlit_renders_sor_and_auxiliary_pills_and_opens_target_pdf():
    from streamlit.testing.v1 import AppTest

    def app_fn():
        import os as _os
        import sys as _sys
        root_dir = _os.getcwd()
        src_dir = _os.path.join(root_dir, "src")
        if src_dir not in _sys.path:
            _sys.path.insert(0, src_dir)
        import streamlit as st
        import citation_render as cr

        sor_pills = cr.resolve_citation_pills(
            [],
            trazabilidad=[{
                "id_conocimiento": "SOR-2026-08-P180-S194",
                "article_id": "Art. 15",
                "pdf_page_index": 180,
                "exact_quote": "Score rule",
            }],
            lang="es",
        )
        aux_pills = cr.build_auxiliary_pills([{
            "passage_id": "EXPLANATORY_GUIDE::P0016",
            "doc_id": "EXPLANATORY_GUIDE",
            "authority_level": 2,
            "document_title": "Explanatory Guide",
            "heading": "Bridge",
            "pages": [16],
            "has_diagram": True,
            "quoted": True,
        }], lang="es", root=root_dir)

        def on_sel(p):
            st.session_state.pdf_doc_id = p.get("doc_id") or cr.PRIMARY_DOC_ID
            st.session_state.pdf_page = int(p["page"])
            st.session_state.pdf_quote = p["quote"]
            st.session_state.pdf_article = p["label"]
            st.session_state.pdf_visible = True

        cr.render_pills(st, [*sor_pills, *aux_pills], "ijf_cit_pills_0",
                        # Emoji como escape: AppTest.from_function escribe este codigo con la codificacion por defecto
                        # del sistema (cp1252 en Windows), que no admite el emoji literal.
                        "\U0001f4cc Citas Oficiales Verificadas (clic para examinar en visor PDF):", on_sel)

    prev_cwd = os.getcwd()
    try:
        os.chdir(ROOT)
        at = AppTest.from_function(app_fn)
        at.run()
        labels = [b.label for b in at.button]
        assert labels == ["📍 Art. 15 · Pág. 180", "📘 Guía Arbitral IJF · Pág. 16"]

        at.button[1].click().run()
        assert at.session_state.pdf_doc_id == "EXPLANATORY_GUIDE"
        assert at.session_state.pdf_page == 16
        assert at.session_state.pdf_article == "Guía Arbitral IJF"
        assert at.session_state.pdf_visible is True
    finally:
        os.chdir(prev_cwd)

    entry = C.resolve_document_entry("EXPLANATORY_GUIDE", root=ROOT)
    assert entry["doc_id"] == "EXPLANATORY_GUIDE"
    assert os.path.isfile(entry["path"])


def test_auxiliary_theme_tokens_defined_in_both_themes():
    for vars_block in (C.THEME_VARS_LIGHT, C.THEME_VARS_DARK):
        for tok in ("--ijf-ref-aux-color", "--ijf-ref-aux-bg", "--ijf-ref-aux-border", "--ijf-ref-aux-hover-bg"):
            assert tok in vars_block


def test_rag_engine_forwards_auxiliary_context_to_the_ui():
    """Puente M9c -> M9d: RagEngine.query() entrega a app.py el 'auxiliary_context' de ADA (pildoras de nivel 2-3)."""
    from rag_engine import RagEngine

    aux = [{"passage_id": "EXPLANATORY_GUIDE::P0016", "doc_id": "EXPLANATORY_GUIDE", "authority_level": 2,
            "document_title": "Explanatory Guide", "heading": "Waza-ari score", "pages": [16],
            "has_diagram": True, "quoted": True}]

    class _FakeAda:
        def analyze_situation(self, *_a, **_k):
            return {"status": "SUCCESS", "mode": "test", "analysis": "Respuesta.", "structured_answer": {},
                    "evidence": [], "related_passages": [], "auxiliary_context": aux}

    engine = RagEngine.__new__(RagEngine)   # sin __init__: no carga corpus ni modelos
    engine.is_2026_08 = True
    engine.ada = _FakeAda()
    res = engine.query("waza-ari tras infracción leve")
    assert res["auxiliary_context"] == aux
    _FakeAda.analyze_situation = lambda self, *_a, **_k: {"status": "ABSTAIN", "analysis": "x", "evidence": []}
    assert engine.query("sin contexto auxiliar")["auxiliary_context"] == []
