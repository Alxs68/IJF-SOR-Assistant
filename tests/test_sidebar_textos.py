"""Textos de la barra lateral (auditoria 2026-11-21): vigentes, coherentes ES/EN y sin promesas que el sistema no cumple.
Sin red ni modelos."""
import os
import re
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "src"))

from corpus_config import get_active_corpus_config  # noqa: E402
from i18n import TRANSLATIONS, t  # noqa: E402

SIDEBAR_KEYS = [
    "sidebar_howto_title", "sidebar_about_title", "sidebar_about_project_title", "sidebar_about_project_content",
    "sidebar_rules_edition", "sidebar_sources_title", "sidebar_sources_content", "sidebar_author_title",
    "sidebar_author_content", "sidebar_version_title", "sidebar_version_rules", "sidebar_source_hash",
    "sidebar_version_label", "availability_title", "availability_desc", "sidebar_admin_title",
] + [f"sidebar_howto_{k}_{p}" for k in ("ask", "read", "abstain", "history", "notice") for p in ("title", "content")]

# Afirmaciones que la auditoria encontro incorrectas o desactualizadas.
OBSOLETE = [r"gratuit", r"free[- ]tier", r"Modo Alternativo Local", r"Local Alternative Mode", r"predefinid",
            r"quick suggestions", r"Lean RRE", r"3\.2\.0", r"15 consultas", r"1[.,]500", r"comunicados y otros recursos",
            r"technical circulars"]


@pytest.mark.parametrize("lang", ["es", "en"])
def test_sidebar_keys_present_and_obsolete_claims_gone(lang):
    for k in SIDEBAR_KEYS:
        assert isinstance(TRANSLATIONS[lang].get(k), str) and TRANSLATIONS[lang][k].strip(), k
    text = " ".join(TRANSLATIONS[lang][k] for k in SIDEBAR_KEYS)
    for pat in OBSOLETE:
        assert not re.search(pat, text, re.I), pat
    for gone in ("quota_info_title", "quota_info_desc", "sidebar_docs_expander_title", "sidebar_guide_quick_content"):
        assert gone not in TRANSLATIONS[lang]


def test_edition_matches_active_corpus():
    label = get_active_corpus_config()["version_label"]          # "14 August 2026 (Official)"
    assert "14 August 2026" in label
    assert "14 August 2026" in t("sidebar_rules_edition", "en")
    assert "14 de agosto de 2026" in t("sidebar_rules_edition", "es")
    for lang in ("es", "en"):
        ed = t("sidebar_rules_edition", lang)
        assert ed in t("sidebar_sources_content", lang, edition=ed)
        assert ed in t("sidebar_version_rules", lang, edition=ed)


def test_sources_say_sor_is_the_only_basis():
    assert "exclusivamente en el SOR" in t("sidebar_sources_content", "es", edition="x")
    assert "exclusively on the IJF SOR" in t("sidebar_sources_content", "en", edition="x")
    assert "no sustituyen al SOR" in t("sidebar_sources_content", "es", edition="x")


def test_abstention_and_availability_describe_real_behaviour():
    assert "se abstiene" in t("sidebar_howto_abstain_content", "es")
    assert "abstains" in t("sidebar_howto_abstain_content", "en")
    assert "no genera respuestas sin comprobar" in t("availability_desc", "es")
    assert "does not produce unchecked answers" in t("availability_desc", "en")


def test_ui_labels_named_in_help_exist():
    for lang, send, hist, fb in (("es", "Enviar", "Historial de consultas", "Ayúdanos a mejorar"),
                                 ("en", "Submit", "Query history", "Help us improve")):
        assert send in t("send_btn", lang) and hist in t("tab_query_history", lang, n=0)
        assert fb in t("feedback_expander", lang)
        help_text = t("sidebar_howto_ask_content", lang) + t("sidebar_howto_history_content", lang)
        assert send in help_text and hist in help_text and fb in help_text


def test_app_sidebar_order_and_guide_linked():
    with open(os.path.join(ROOT, "app.py"), encoding="utf-8") as f:
        src = f.read()
    block = src[src.index("with st.sidebar:"):src.index("Client-side Exclusive Accordion")]
    order = [block.index(s) for s in ('t("lang_selector_label"', '"🎨 "', 't("sidebar_howto_title"',
                                       't("sidebar_about_title"', "t('availability_title'", 't("sidebar_admin_title"')]
    assert order == sorted(order)
    assert "quota_info" not in block
    # La guia de uso v1.5.0 se descarga desde "Acerca del asistente", antes de "Disponibilidad del servicio".
    about, avail = block.index('t("sidebar_about_title"'), block.index("t('availability_title'")
    assert about < block.index("_user_guide_pdf()") < block.index('t("sidebar_guide_btn"') < avail
    # Sin duplicar el boton PWA de la cabecera ni truncar el SHA-256 oficial ni referencias a modulos eliminados.
    assert "get_install_button_html" not in block
    assert 'source_sha256"][:16]' not in block
    assert "mcp_server" not in block and "unified_extraction_pipeline" not in block


def test_sidebar_edition_pages_engine_and_full_sha256():
    cfg = get_active_corpus_config()
    assert cfg["source_sha256"].upper() == "9426B10D11C21A4CB9EB23150C2C4FC95BFCD463511E66BA451D2CFF005AE620"
    assert "298 páginas" in t("sidebar_rules_edition", "es")
    assert "298 pages" in t("sidebar_rules_edition", "en")
    assert "IJF SOR — 14 de agosto de 2026 (298 páginas)" in t(
        "sidebar_version_rules", "es", edition=t("sidebar_rules_edition", "es")
    )
    assert "IJF SOR — 14 August 2026 (298 pages)" in t(
        "sidebar_version_rules", "en", edition=t("sidebar_rules_edition", "en")
    )
    for lang in ("es", "en"):
        eng = t("sidebar_version_engine", lang)
        assert "Gemini" in eng and "Groq" in eng and "RRE" in eng and "ADA" in eng
        # Sin menciones obsoletas en el banner de respaldo local
        banner = t("local_fallback_banner_desc", lang)
        assert "free-tier" not in banner.lower() and "gratuito" not in banner.lower()


def test_user_guide_pdf_matches_app_version():
    import pypdf
    path = os.path.join(ROOT, "docs", "guides", "IJF_SOR_Assistant_Guia_Usuario.pdf")
    with open(path, "rb") as f:
        assert f.read(5) == b"%PDF-"
    from app_version import APP_VERSION
    reader = pypdf.PdfReader(path)
    assert f"v{APP_VERSION}" in (reader.metadata.title or "")
    full_guide_text = "\n".join((p.extract_text() or "") for p in reader.pages)
    assert APP_VERSION in reader.pages[0].extract_text()
    assert "298 páginas" in full_guide_text
    assert "PWA" in full_guide_text
    assert "9426B10D11C21A4CB9EB23150C2C4FC95BFCD463511E66BA451D2CFF005AE620" in full_guide_text
    for lang in ("es", "en"):
        assert "PDF" in t("sidebar_guide_btn", lang)
        assert APP_VERSION in t("sidebar_guide_help", lang, version=APP_VERSION)
