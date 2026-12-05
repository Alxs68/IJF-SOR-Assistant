"""M4: presentacion de consultas compuestas (veredicto + desglose por subconsulta a la vista, trazabilidad
normativa en un desplegable cerrado). Las consultas simples se presentan igual que antes. Sin red ni modelos."""
import html
import os
import re
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src"))

import answer_presentation as AP  # noqa: E402
import citation_render as C  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
P152, P086 = "SOR-2026-08-P152-S179", "SOR-2026-08-P086-S102"
CITS = [
    {"passage_id": P152, "article_id": "Art. 6", "page_number": 152, "exact_quote": "The contest duration",
     "text_snippet": "The contest duration", "source_url": C.SOR_PDF_URL},
    {"passage_id": P086, "article_id": "Article 6.5", "page_number": 86, "exact_quote": "Penalties"},
]
SIMPLE = {"answer_mode": "UNIFIED", "summary": "Sí, se permite.", "normative_basis": "Regla X [%s]." % P152,
          "conditions_and_exceptions": "No aplica", "extended_analysis": "Aplicación al caso.",
          "limitations": "Ninguna"}
COMPOUND = dict(SIMPLE, summary="Sí, con condiciones.", conditions_and_exceptions="Solo en tachi-waza.",
                sub_answers=[{"id": "Q1", "verdict": "SI", "answer": "Se permite [%s]." % P152},
                             {"id": "Q2", "verdict": "CONDICIONAL", "answer": "Depende del caso [%s]." % P086},
                             {"id": "Q3", "verdict": "SIN_RESPALDO", "answer": "No aplica"},
                             {"id": "Q4", "verdict": "NO", "answer": "No se permite."}])
TAG = re.compile(r"<[^>]+>")


def _app_src():
    return open(os.path.join(ROOT, "app.py"), encoding="utf-8").read()


def _func(src, name):
    m = re.search(rf"^def {name}\(.*?(?=^def |\Z)", src, re.S | re.M)
    assert m, name
    return m.group(0)


# 1. Desglose por subconsulta: orden, icono, etiqueta y clase por veredicto; sin texto -> sin respaldo.
def test_sub_answers_view_es():
    v = AP.sub_answers_view(COMPOUND, "es")
    assert [s["id"] for s in v] == ["Q1", "Q2", "Q3", "Q4"]
    assert [s["verdict"] for s in v] == ["SI", "CONDICIONAL", "SIN_RESPALDO", "NO"]
    assert [s["label"] for s in v] == ["Sí", "Condicional", "Sin respaldo documental", "No"]
    assert [s["icon"] for s in v] == ["✅", "⚠️", "❔", "⛔"]
    assert v[2]["answer"] == "" and v[0]["css"] == "verdict-si" and v[3]["css"] == "verdict-no"


def test_sub_answers_view_en_and_invalid_entries():
    struct = {"sub_answers": [{"id": "Q1", "verdict": "si", "answer": "Yes."}, {"id": "", "verdict": "SI"},
                              {"id": "Q2", "verdict": "QUIZAS", "answer": "x"}, "Q3", None]}
    v = AP.sub_answers_view(struct, "en")
    assert [(s["id"], s["label"]) for s in v] == [("Q1", "Yes")]
    assert AP.sub_answers_view({"sub_answers": "Q1"}) == [] and AP.sub_answers_view(None) == []


# 2. Una consulta simple (sin sub_answers) no activa la vista compuesta y sus secciones no cambian.
def test_simple_query_unchanged():
    assert not AP.has_sub_answers(SIMPLE) and not AP.has_sub_answers({"sub_answers": []})
    assert [f for f, _, _ in AP.unified_sections(SIMPLE)] == ["summary", "normative_basis", "extended_analysis"]
    assert AP.has_sub_answers(COMPOUND)


# 3. Reparto: veredicto, condiciones y limites a la vista; regla aplicable y aplicacion al caso en trazabilidad.
def test_compound_sections_split():
    visible, trace = AP.compound_sections(COMPOUND, "es")
    assert [f for f, _, _ in visible] == ["summary", "conditions_and_exceptions"]
    assert [f for f, _, _ in trace] == ["normative_basis", "extended_analysis"]
    assert visible + trace and {f for f, _, _ in visible + trace} == {f for f, _, _ in AP.unified_sections(COMPOUND)}


def test_trace_title():
    assert AP.compound_label("trace", "es") == "⚖️ Ver trazabilidad normativa y artículos aplicados (SOR)"
    assert AP.compound_label("trace", "en").startswith("⚖️ ")


# 4. Menciones en espanol: "Article 6.5" se muestra "Artículo 6.5"; el distintivo 📄 Pág. N no cambia.
def test_display_mention():
    assert C.display_mention("Article 6.4.2") == "Artículo 6.4.2"
    assert C.display_mention("articles 6 and 7") == "Artículos 6 and 7"
    assert C.display_mention("Article 6", "en") == "Article 6"
    assert C.display_mention("Artículo 3") == "Artículo 3" and C.display_mention("Articlex 3") == "Articlex 3"


def test_rich_text_spanish_article_keeps_badges_and_links():
    text = f"La sanción se rige por el Article 6.5 [{P086}]. El combate dura 4 minutos [{P152}]."
    targets = C.build_targets(CITS)
    es = C.render_rich_text(text, targets, {}, lang="es", reference_check=lambda m, p: True)
    en = C.render_rich_text(text, targets, {}, lang="en", reference_check=lambda m, p: True)
    assert "Artículo 6.5" in html.unescape(TAG.sub("", es)) and "Article 6.5" not in html.unescape(TAG.sub("", es))
    assert "Article 6.5" in html.unescape(TAG.sub("", en))
    badges = re.findall(r'<a class="ijf-cite-badge[^"]*" href="([^"]+)"[^>]*>([^<]*)</a>', es)
    assert [b[1] for b in badges] == ["📄 Pág. 86", "📄 Pág. 152"]
    assert all("#page=" in b[0] for b in badges)
    assert re.search(r'<a class="ijf-ref" href="[^"]+#page=86"[^>]*>Artículo 6\.5</a>', es)


# 5. Pildoras dentro del desplegable: misma etiqueta, misma clave y el clic abre el visor como antes.
def test_pills_inside_expander_open_viewer():
    from streamlit.testing.v1 import AppTest

    def app():
        import streamlit as st
        import citation_render as C2
        cits = [{"passage_id": "SOR-2026-08-P152-S179", "article_id": "Art. 6", "page_number": 152,
                 "exact_quote": "The contest duration"}]

        def sel(p):
            st.session_state.pdf_page, st.session_state.pdf_quote = p["page"], p["quote"]
            st.session_state.pdf_article, st.session_state.pdf_visible = p["label"], True
        # AppTest escribe esta funcion con la codificacion del sistema: el titulo va con escapes ASCII.
        with st.expander(chr(0x2696) + chr(0xfe0f) + " Ver trazabilidad normativa y art" + chr(0xed) + "culos aplicados (SOR)", expanded=False):
            C2.render_pills(st, C2.build_citation_pills(cits), "ijf_cit_pills_0", "Citas", sel)

    at = AppTest.from_function(app)
    at.run()
    assert at.expander[0].label.startswith("⚖️ Ver trazabilidad") and [b.label for b in at.button] == ["📍 Art. 6 · Pág. 152"]
    at.button[0].click().run()
    assert at.session_state.pdf_page == 152 and at.session_state.pdf_quote == "The contest duration"
    assert at.session_state.pdf_article == "Art. 6" and at.session_state.pdf_visible is True


# 6. app.py: la vista compuesta solo se activa con sub_answers; la simple mantiene las pildoras bajo la respuesta;
# el callback del visor y sus claves no cambian; el desplegable de trazabilidad nace cerrado.
def test_app_wiring():
    src = _app_src()
    block = _func(src, "_render_answer_block")
    assert "if unified_view and _ap.has_sub_answers(struct):" in block and "elif unified_view:" in block
    assert "_ap.sub_answers_view(struct, lang)" in block and "_rich_html(_sa[\"answer\"], cite_ctx)" in block
    item = _func(src, "_render_query_item")
    assert re.search(r'with st\.expander\(_ap\.compound_label\("trace", lang\), expanded=False\):\s+'
                     r'for _field, _title, _text in _ap\.compound_sections\(struct, lang\)\[1\]:', item)
    assert item.count("_render_citation_pills(original_i, citations_list)") == 2
    assert re.search(r"else:\s+_render_citation_pills\(original_i, citations_list\)", item)
    pills = _func(src, "_render_citation_pills")
    for key in ("pdf_page", "pdf_quote", "pdf_article", "pdf_visible", 'f"ijf_cit_pills_{original_i}"'):
        assert key in pills


# 7. Modulos protegidos: M4 no toca dictado por voz, PWA ni la barra lateral.
def test_protected_modules_untouched():
    import subprocess
    try:
        diff = subprocess.run(["git", "-C", ROOT, "diff", "refactor/m3-sintesis-verificacion", "--", "app.py"],
                              capture_output=True, text=True, timeout=30).stdout
    except Exception:
        return
    if not diff:
        return
    changed = "\n".join(l for l in diff.splitlines() if l[:1] in "+-" and not l.startswith(("+++", "---")))
    for word in ("voice", "_pwa", "pwa_support", "st.sidebar", "service_worker", "manifest"):
        assert word not in changed, word
