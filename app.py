import streamlit as st
import streamlit.components.v1 as components
import os
import sys
import base64
import re
import html
import io
import time
import unicodedata
import pypdf

from dotenv import load_dotenv

if os.path.exists('.env'):
    load_dotenv()


def _apply_production_flags(compose_path=os.path.join(os.path.dirname(os.path.abspath(__file__)), "docker-compose.yml")):
    """Flags de produccion en local: los declara UNA vez 'docker-compose.yml' (bloque environment). Se aplican por
    defecto antes de importar los modulos que los leen al cargarse; el entorno real y '.env' tienen prioridad.
    Las claves de API no estan ahi (van solo en .env). En el contenedor compose ya los define: no cambia nada."""
    try:
        with open(compose_path, encoding="utf-8") as fh:
            text = fh.read()
    except OSError:
        return {}
    applied = {}
    for key, value in re.findall(r'(?m)^\s+([A-Z][A-Z0-9_]+):\s*"([^"]*)"', text):
        default = re.fullmatch(r"\$\{[A-Z0-9_]+:-(.*)\}", value)
        value = default.group(1) if default else value
        if "${" not in value and key not in os.environ:
            os.environ[key] = applied[key] = value
    return applied


if os.environ.get("IJF_PRODUCTION_FLAGS", "1").strip() != "0":   # la suite de pruebas lo pone a 0 (tests/conftest.py)
    _apply_production_flags()

sys.path.append(os.path.join(os.path.dirname(os.path.abspath(__file__)), 'src'))

from rag_engine import RagEngine
from citation_resolver import RESOURCE_DETAILS, resolve_url, _rrm_manager
from llm_provider import MultiProviderLLMManager
from feedback_manager import (
    record_observation,
    is_admin_configured,
    verify_admin_token,
    list_observations_protected,
    get_observation_attachment_bytes,
    update_observation_status_protected,
    export_observations_csv,
    get_feedback_metrics,
    VALID_STATUSES,
    TIPOS_NOVEDAD
)
from i18n import t
from response_structurer import clean_presentation_text, sanitize_presentation_html
import answer_presentation as _ap
import citation_render as _cr
import voice_input as _voice
import pwa_support as _pwa
from app_version import APP_VERSION
from usage_tracker import get_usage_tracker, record_user_query

usage_tracker = get_usage_tracker()

def render_custom_html(html_content: str):
    """Inserta HTML en la UI evitando la interpretacion CommonMark como bloque de codigo."""
    if hasattr(st, "html"):
        st.html(html_content)
    else:
        st.markdown(html_content, unsafe_allow_html=True)


logo_dir = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'assets')
logo_path = os.path.join(logo_dir, 'logo.svg')

st.set_page_config(
    page_title="IJF SOR Assistant",
    page_icon="🥋",
    layout="wide",
    initial_sidebar_state="expanded"
)

# Instancia experimental (Fase 11): aviso visible solo si el despliegue define IJF_DEPLOY_LABEL.
_deploy_label = os.environ.get("IJF_DEPLOY_LABEL", "").strip()
if _deploy_label:
    st.warning(f"🧪 {_deploy_label}")

if "app_theme" not in st.session_state:
    st.session_state.app_theme = "auto"

theme_mode = st.session_state.get("app_theme", "auto")

light_theme_vars = """
        --ijf-text-color: #0f172a;
        --ijf-blue: #003399;
        --ijf-blue-light: #1d4ed8;
        --ijf-blue-accent: #2563eb;
        --ijf-red: #ED1C24;
        --kun-bg: #F8FAFC;
        --kun-border: #E2E8F0;
        --ijf-metric-val: #003399;
        --ijf-metric-lbl: #4B5563;
        --ijf-cit-label: #1e3a8a;
        --ijf-btn-border: rgba(128, 128, 128, 0.25);
        --ijf-btn-hover-border: #003399;
        --ijf-btn-hover-color: #003399;
        --ijf-btn-hover-bg: rgba(0, 51, 153, 0.08);
        --ijf-tier1-bg: rgba(37, 99, 235, 0.06);
        --surface-hover-bg: #e6eefc;
        --surface-hover-color: #1d4ed8;
        --surface-selected-bg: #dbe7fd;
        --surface-selected-color: #1e3a8a;
        --surface-disabled-color: #64748b;
        --ijf-tier1-border: #2563eb;
        --ijf-tier1-outline: rgba(37, 99, 235, 0.15);
        --ijf-title-color: #1d4ed8;
        --ijf-subtitle-color: #475569;
        --ijf-caption-color: #475569;
        --ijf-tooltip-bg: #1e293b;
        --ijf-tooltip-color: #f8fafc;
        --ijf-tooltip-border: #334155;
        --ijf-help-bg: rgba(29, 78, 216, 0.10);
        --status-conn-bg: #D1FAE5;
        --status-conn-color: #065F46;
        --status-conn-border: #A7F3D0;
        --status-off-bg: #FEF3C7;
        --status-off-color: #92400E;
        --status-off-border: #FDE68A;
        --surface-main-bg: #ffffff;
        --surface-sidebar-bg: #F8FAFC;
        --surface-header-bg: rgba(255, 255, 255, 0.95);
        --surface-card-bg: #F8FAFC;
        --surface-card-border: #E2E8F0;
        --surface-input-bg: #F1F5F9;
        --surface-input-color: #0f172a;
        --surface-input-border: #cbd5e1;
        --surface-numinput-border: #64748b;
        --surface-expander-bg: #F8FAFC;
        --surface-expander-border: #E2E8F0;
        --background-color: #ffffff;
        --secondary-background-color: #F8FAFC;
        --text-color: #0f172a;
"""

dark_theme_vars = """
        --ijf-text-color: #f8fafc;
        --ijf-blue: #60a5fa;
        --ijf-blue-light: #3b82f6;
        --ijf-blue-accent: #60a5fa;
        --ijf-red: #f87171;
        --kun-bg: #1e293b;
        --kun-border: #334155;
        --ijf-metric-val: #60a5fa;
        --ijf-metric-lbl: #9ca3af;
        --ijf-cit-label: #93c5fd;
        --ijf-btn-border: rgba(255, 255, 255, 0.20);
        --ijf-btn-hover-border: #60a5fa;
        --ijf-btn-hover-color: #93c5fd;
        --ijf-btn-hover-bg: rgba(59, 130, 246, 0.16);
        --ijf-tier1-bg: rgba(59, 130, 246, 0.14);
        --surface-hover-bg: #1f3a60;
        --surface-hover-color: #dbeafe;
        --surface-selected-bg: #1e40af;
        --surface-selected-color: #ffffff;
        --surface-disabled-color: #94a3b8;
        --ijf-tier1-border: #3b82f6;
        --ijf-tier1-outline: rgba(59, 130, 246, 0.25);
        --ijf-title-color: #60a5fa;
        --ijf-subtitle-color: #94a3b8;
        --ijf-caption-color: #f1f5f9;
        --ijf-tooltip-bg: #0f172a;
        --ijf-tooltip-color: #f8fafc;
        --ijf-tooltip-border: #475569;
        --ijf-help-bg: rgba(59, 130, 246, 0.15);
        --status-conn-bg: rgba(16, 185, 129, 0.18);
        --status-conn-color: #34d399;
        --status-conn-border: rgba(52, 211, 153, 0.35);
        --status-off-bg: rgba(245, 158, 11, 0.18);
        --status-off-color: #fbbf24;
        --status-off-border: rgba(251, 191, 36, 0.35);
        --surface-main-bg: #0e1117;
        --surface-sidebar-bg: #1e293b;
        --surface-header-bg: rgba(14, 17, 23, 0.95);
        --surface-card-bg: #1e293b;
        --surface-card-border: #334155;
        --surface-input-bg: #1e293b;
        --surface-input-color: #f8fafc;
        --surface-input-border: #475569;
        --surface-numinput-border: #475569;
        --surface-expander-bg: #1e293b;
        --surface-expander-border: #334155;
        --background-color: #0e1117;
        --secondary-background-color: #1e293b;
        --text-color: #f8fafc;
"""

# Tokens de color de las referencias normativas (enlaces, distintivos y pildoras) en ambos temas.
light_theme_vars += _cr.THEME_VARS_LIGHT
dark_theme_vars += _cr.THEME_VARS_DARK

if theme_mode == "dark":
    active_theme_tokens = f":root {{\n{dark_theme_vars}\n}}"
elif theme_mode == "light":
    active_theme_tokens = f":root {{\n{light_theme_vars}\n}}"
else:  # "auto"
    active_theme_tokens = f"""
    :root {{
        {light_theme_vars}
    }}
    @media (prefers-color-scheme: dark) {{
        :root {{
            {dark_theme_vars}
        }}
    }}
    """

# Custom Styling for modern premium UI
st.markdown(f"""
<style>
    .block-container {{
        padding-top: 0.8rem !important;
        padding-bottom: 1.5rem !important;
    }}

    {active_theme_tokens}

    /* Dynamic Theme Surface Overrides */
    .stApp {{
        background-color: var(--surface-main-bg) !important;
        color: var(--ijf-text-color) !important;
    }}
    [data-testid="stSidebar"] {{
        background-color: var(--surface-sidebar-bg) !important;
        color: var(--ijf-text-color) !important;
    }}
    [data-testid="stSidebar"] .stMarkdown,
    [data-testid="stSidebar"] p,
    [data-testid="stSidebar"] span,
    [data-testid="stSidebar"] label {{
        color: var(--ijf-text-color);
    }}
    [data-testid="stHeader"] {{
        background-color: var(--surface-header-bg) !important;
    }}
    /* Campos de Entrada de Texto y TextAreas (Abolir fondos blancos, maxima legibilidad) */
    .stTextInput,
    .stTextArea,
    [data-testid="stTextInput"],
    [data-testid="stTextArea"] {{
        background-color: transparent !important;
    }}

    .stTextInput input,
    .stTextArea textarea,
    [data-testid="stTextInputField"],
    [data-testid="stTextInputRootElement"],
    [data-testid="stTextAreaRootElement"],
    div[data-baseweb="input"],
    div[data-baseweb="base-input"],
    div[data-baseweb="textarea"] {{
        background-color: var(--surface-input-bg) !important;
        color: var(--surface-input-color) !important;
        border-color: var(--surface-input-border) !important;
    }}

    [data-testid="stTextInputRootElement"],
    div[data-baseweb="input"],
    [data-testid="stTextAreaRootElement"],
    div[data-baseweb="textarea"] {{
        background-color: var(--surface-input-bg) !important;
        border: 1.5px solid var(--surface-input-border) !important;
        border-radius: 8px !important;
        transition: all 0.2s ease-in-out !important;
    }}

    .stTextInput input,
    [data-testid="stTextInputField"],
    .stNumberInput input,
    [data-testid="stNumberInputField"],
    .stTextArea textarea {{
        background-color: transparent !important;
        color: var(--surface-input-color) !important;
        -webkit-text-fill-color: var(--surface-input-color) !important;
        border: none !important;
    }}
    /* Botones -/+ del campo numerico: mismo texto que el campo; hover con los tokens opacos del tema */
    [data-testid="stNumberInputStepDown"],
    [data-testid="stNumberInputStepUp"] {{
        background-color: var(--surface-input-bg) !important;
        color: var(--surface-input-color) !important;
    }}
    [data-testid="stNumberInputStepDown"]:hover:not(:disabled),
    [data-testid="stNumberInputStepUp"]:hover:not(:disabled) {{
        background-color: var(--surface-hover-bg) !important;
        color: var(--surface-hover-color) !important;
    }}
    [data-testid="stNumberInputStepDown"]:disabled,
    [data-testid="stNumberInputStepUp"]:disabled {{
        color: var(--surface-disabled-color) !important;
    }}
    /* Campo numerico (pagina del visor PDF): todas las capas del widget toman el fondo del tema ACTIVO de la app.
       Sin esto, la capa interna de Streamlit conserva el fondo del tema del sistema y, si no coincide con el de
       la app, el texto queda ilegible (claro sobre claro u oscuro sobre oscuro). */
    [data-testid="stNumberInputContainer"],
    [data-testid="stNumberInput"] div[data-baseweb="input"],
    [data-testid="stNumberInput"] div[data-baseweb="base-input"],
    [data-testid="stNumberInput"] input {{
        background-color: var(--surface-input-bg) !important;
        color: var(--surface-input-color) !important;
        -webkit-text-fill-color: var(--surface-input-color) !important;
        caret-color: var(--surface-input-color) !important;
    }}
    [data-testid="stNumberInputContainer"] {{
        /* Borde propio del campo de pagina: en claro el gris de los demas campos queda en 1.48:1 sobre blanco. */
        border: 1.5px solid var(--surface-numinput-border) !important;
        border-radius: 8px !important;
    }}
    [data-testid="stNumberInputContainer"]:hover {{
        border-color: var(--ijf-blue-accent) !important;
    }}
    [data-testid="stNumberInputContainer"]:focus-within {{
        border-color: var(--ijf-blue-accent) !important;
        box-shadow: 0 0 0 2px rgba(59, 130, 246, 0.35) !important;
    }}
    [data-testid="stNumberInput"] input::placeholder {{
        color: var(--ijf-subtitle-color) !important;
        -webkit-text-fill-color: var(--ijf-subtitle-color) !important;
    }}
    /* Contenedores con borde (st.container(border=True)): el borde base de Streamlit es casi invisible en oscuro.
       Solo cambia el color; los bloques sin borde no se ven afectados. */
    [data-testid="stVerticalBlock"] {{
        border-color: var(--surface-input-border) !important;
    }}
    /* Interruptor (st.toggle) apagado: pista visible en ambos temas; encendido conserva el color primario. */
    [data-testid="stCheckbox"] label[data-baseweb="checkbox"]:has(input[aria-checked="false"]) > div:first-child {{
        background-color: var(--ijf-subtitle-color) !important;
    }}

    [data-testid="stTextInputRootElement"]:hover,
    div[data-baseweb="input"]:hover,
    [data-testid="stTextAreaRootElement"]:hover,
    div[data-baseweb="textarea"]:hover {{
        background-color: var(--surface-hover-bg) !important;
        border-color: var(--ijf-blue-accent) !important;
    }}

    [data-testid="stTextInputRootElement"]:focus-within,
    div[data-baseweb="input"]:focus-within,
    [data-testid="stTextAreaRootElement"]:focus-within,
    div[data-baseweb="textarea"]:focus-within {{
        background-color: var(--surface-input-bg) !important;
        border-color: var(--ijf-blue-accent) !important;
        box-shadow: 0 0 0 2px rgba(59, 130, 246, 0.35) !important;
    }}

    .stTextInput input::placeholder,
    .stTextArea textarea::placeholder,
    input::placeholder,
    textarea::placeholder {{
        color: var(--ijf-subtitle-color) !important;
        opacity: 0.85 !important;
        font-style: italic !important;
        font-size: 0.93rem !important;
    }}

    /* Boton "Enviar" y Formularios (stFormSubmitButton): Abolir fondo blanco, diseno institucional IJF */
    div[data-testid="stFormSubmitButton"] button,
    [data-testid="stBaseButton-secondaryFormSubmit"],
    [data-testid="stBaseButton-primaryFormSubmit"],
    button[kind="secondaryFormSubmit"],
    button[kind="primaryFormSubmit"],
    button[data-testid*="FormSubmit" i] {{
        background: linear-gradient(135deg, #1d4ed8 0%, #2563eb 100%) !important;
        color: #ffffff !important;
        border: 1.5px solid #3b82f6 !important;
        border-radius: 8px !important;
        padding: 0.45rem 1.2rem !important;
        font-weight: 600 !important;
        font-size: 0.92rem !important;
        box-shadow: 0 2px 6px rgba(0, 0, 0, 0.25) !important;
        cursor: pointer !important;
        transition: all 0.2s ease-in-out !important;
        white-space: nowrap !important;
    }}

    div[data-testid="stFormSubmitButton"] button p,
    div[data-testid="stFormSubmitButton"] button span,
    div[data-testid="stFormSubmitButton"] button div,
    [data-testid="stBaseButton-secondaryFormSubmit"] p,
    [data-testid="stBaseButton-secondaryFormSubmit"] span {{
        color: #ffffff !important;
        font-weight: 600 !important;
    }}

    div[data-testid="stFormSubmitButton"] button:hover,
    [data-testid="stBaseButton-secondaryFormSubmit"]:hover,
    button[kind="secondaryFormSubmit"]:hover {{
        background: linear-gradient(135deg, #1e40af 0%, #1d4ed8 100%) !important;
        border-color: #60a5fa !important;
        color: #ffffff !important;
        box-shadow: 0 4px 12px rgba(37, 99, 235, 0.45) !important;
        transform: translateY(-1px) !important;
    }}

    div[data-testid="stFormSubmitButton"] button:hover p,
    div[data-testid="stFormSubmitButton"] button:hover span {{
        color: #ffffff !important;
    }}

    div[data-testid="stFormSubmitButton"] button:active,
    [data-testid="stBaseButton-secondaryFormSubmit"]:active {{
        background: #1e3a8a !important;
        transform: translateY(0) !important;
    }}

    /* Botones Secundarios Generales (stButton) - Sin fondos blancos */
    div[data-testid="stButton"] button,
    button[data-testid="baseButton-secondary"],
    button[kind="secondary"] {{
        background-color: var(--surface-card-bg) !important;
        border: 1.5px solid var(--surface-card-border) !important;
        border-radius: 8px !important;
        padding: 0.4rem 0.9rem !important;
        text-align: center !important;
        color: var(--ijf-text-color) !important;
        font-family: 'Inter', sans-serif !important;
        font-size: 0.88rem !important;
        cursor: pointer !important;
        transition: all 0.2s ease-in-out !important;
        box-shadow: 0 2px 4px rgba(0, 0, 0, 0.15) !important;
    }}

    div[data-testid="stButton"] button p,
    div[data-testid="stButton"] button span {{
        color: var(--ijf-text-color) !important;
        font-weight: 500 !important;
    }}

    div[data-testid="stButton"] button:hover,
    button[data-testid="baseButton-secondary"]:hover {{
        background-color: var(--surface-hover-bg) !important;
        border-color: var(--ijf-blue-accent) !important;
        color: var(--surface-hover-color) !important;
        transform: translateY(-1px) !important;
        box-shadow: 0 4px 10px rgba(0, 0, 0, 0.25) !important;
    }}

    div[data-testid="stButton"] button:hover p,
    div[data-testid="stButton"] button:hover span {{
        color: var(--surface-hover-color) !important;
    }}
    div[data-testid="stButton"] button:disabled,
    div[data-testid="stButton"] button:disabled p {{
        color: var(--surface-disabled-color) !important;
        opacity: 0.75 !important;
        cursor: not-allowed !important;
    }}

    /* Botones de Descarga (stDownloadButton) - Sin fondos blancos */
    [data-testid="stDownloadButton"] button {{
        background-color: var(--surface-card-bg) !important;
        border: 1.5px solid var(--surface-card-border) !important;
        border-radius: 8px !important;
        color: var(--ijf-blue-accent) !important;
        padding: 0.45rem 0.95rem !important;
        transition: all 0.2s ease-in-out !important;
        cursor: pointer !important;
    }}

    [data-testid="stDownloadButton"] button p,
    [data-testid="stDownloadButton"] button span {{
        color: var(--ijf-blue-accent) !important;
        font-weight: 600 !important;
    }}

    [data-testid="stDownloadButton"] button:hover {{
        background-color: var(--surface-hover-bg) !important;
        border-color: var(--ijf-blue-accent) !important;
        transform: translateY(-1px) !important;
        box-shadow: 0 4px 10px rgba(0, 0, 0, 0.25) !important;
    }}

    /* Zona de carga de archivos (stFileUploader) */
    [data-testid="stFileUploaderDropzone"],
    [data-testid="stFileUploader"] section {{
        background-color: var(--surface-card-bg) !important;
        border: 1.5px dashed var(--surface-card-border) !important;
        border-radius: 8px !important;
        color: var(--ijf-text-color) !important;
    }}

    [data-testid="stFileUploaderDropzone"] span,
    [data-testid="stFileUploaderDropzone"] div,
    [data-testid="stFileUploaderDropzone"] small {{
        color: var(--ijf-subtitle-color) !important;
    }}

    [data-testid="stFileUploaderDropzone"] button {{
        background-color: var(--surface-input-bg) !important;
        border: 1px solid var(--surface-input-border) !important;
        color: var(--ijf-text-color) !important;
    }}

    /* Apertura del Menú Lateral (Sidebar Toggle Button) sobrio y acorde al tema */
    [data-testid="stExpandSidebarButton"],
    button[aria-label*="Expand sidebar" i],
    button[aria-label*="Abrir barra lateral" i],
    [data-testid="stSidebarCollapsedControl"],
    [data-testid="collapsedControl"] {{
        display: inline-flex !important;
        align-items: center !important;
        justify-content: center !important;
        background: var(--surface-card-bg) !important;
        color: var(--ijf-title-color) !important;
        border: 1.5px solid var(--surface-card-border) !important;
        border-radius: 8px !important;
        padding: 0.35rem 0.85rem !important;
        height: 2.25rem !important;
        box-shadow: 0 2px 6px rgba(0, 0, 0, 0.25) !important;
        cursor: pointer !important;
        transition: all 0.2s ease-in-out !important;
        z-index: 99999 !important;
    }}
    [data-testid="stExpandSidebarButton"]:hover,
    button[aria-label*="Expand sidebar" i]:hover,
    [data-testid="stSidebarCollapsedControl"]:hover,
    [data-testid="collapsedControl"]:hover {{
        background: var(--surface-hover-bg) !important;
        border-color: var(--ijf-title-color) !important;
        color: var(--surface-hover-color) !important;
        transform: translateY(-1px) !important;
        box-shadow: 0 4px 10px rgba(0, 0, 0, 0.35) !important;
    }}
    /* Ocultar las flechas >> para dejar solo el texto sobrio */
    [data-testid="stExpandSidebarButton"] > span,
    [data-testid="stExpandSidebarButton"] [data-testid="stIconMaterial"],
    [data-testid="stExpandSidebarButton"] svg,
    button[aria-label*="Expand sidebar" i] > span,
    button[aria-label*="Expand sidebar" i] [data-testid="stIconMaterial"],
    button[aria-label*="Expand sidebar" i] svg,
    [data-testid="stSidebarCollapsedControl"] button span,
    [data-testid="stSidebarCollapsedControl"] button [data-testid="stIconMaterial"],
    [data-testid="stSidebarCollapsedControl"] button svg,
    [data-testid="collapsedControl"] button span,
    [data-testid="collapsedControl"] button [data-testid="stIconMaterial"],
    [data-testid="collapsedControl"] button svg {{
        display: none !important;
    }}
    [data-testid="stExpandSidebarButton"]::after,
    button[aria-label*="Expand sidebar" i]::after,
    [data-testid="stSidebarCollapsedControl"] button::after,
    [data-testid="collapsedControl"] button::after {{
        content: "☰ Menú lateral";
        font-family: 'Outfit', sans-serif !important;
        font-size: 0.88rem !important;
        font-weight: 600 !important;
        color: inherit !important;
        letter-spacing: 0.01em !important;
        white-space: nowrap !important;
        display: inline-block !important;
    }}

    /* Botón de cierre de barra lateral (abierta) siempre visible */
    [data-testid="stSidebarCollapseButton"] {{
        visibility: visible !important;
        opacity: 1 !important;
    }}
    [data-testid="stSidebarCollapseButton"] button {{
        visibility: visible !important;
        opacity: 1 !important;
        background-color: rgba(37, 99, 235, 0.15) !important;
        border: 1.5px solid rgba(59, 130, 246, 0.5) !important;
        border-radius: 8px !important;
        color: #3b82f6 !important;
        transition: all 0.2s ease-in-out !important;
    }}
    [data-testid="stSidebarCollapseButton"] button:hover {{
        background-color: #2563eb !important;
        color: #ffffff !important;
    }}
    [data-testid="stSidebarCollapseButton"] [data-testid="stIconMaterial"],
    [data-testid="stSidebarCollapseButton"] span {{
        color: inherit !important;
    }}
    /* Header Banner Responsivo para PC y Celulares */
    .app-header-banner {{
        display: flex;
        flex-direction: column;
        align-items: center;
        justify-content: center;
        background-color: var(--secondary-background-color);
        border-bottom: 2px solid var(--ijf-title-color);
        padding: 1.4rem 1rem;
        margin-top: 0.8rem;
        margin-bottom: 1.2rem;
        width: 100%;
        box-shadow: 0 2px 4px rgba(0, 0, 0, 0.05);
        border-radius: 6px;
        position: relative;
        z-index: 99;
        text-align: center;
        gap: 0.75rem;
    }}
    .app-main-title {{
        font-family: 'Outfit', sans-serif !important;
        color: var(--ijf-title-color) !important;
        font-size: clamp(1.25rem, 5.2vw, 2.6rem) !important;
        margin: 0 !important;
        font-weight: 700 !important;
        line-height: 1.15 !important;
        white-space: nowrap !important;
        text-align: center !important;
        max-width: 100% !important;
    }}
    .app-header-logo {{
        width: clamp(75px, 15vw, 105px) !important;
        height: clamp(75px, 15vw, 105px) !important;
        object-fit: contain !important;
        display: block !important;
    }}
    @media (max-width: 640px) {{
        .app-header-banner {{
            padding: 1rem 0.6rem !important;
            margin-top: 0.4rem !important;
            margin-bottom: 0.8rem !important;
            gap: 0.5rem !important;
        }}
        .app-main-title {{
            font-size: 1.35rem !important;
            letter-spacing: -0.01em !important;
            white-space: nowrap !important;
        }}
        .app-header-logo {{
            width: 78px !important;
            height: 78px !important;
        }}
        .app-header-counter-badge {{
            font-size: 0.74rem !important;
            padding: 0.25rem 0.65rem !important;
        }}
    }}

    .app-header-counter-badge {{
        display: inline-flex;
        align-items: center;
        justify-content: center;
        gap: 0.45rem;
        background-color: var(--surface-card-bg);
        border: 1.5px solid var(--surface-card-border);
        border-radius: 20px;
        padding: 0.35rem 0.95rem;
        font-size: 0.84rem;
        font-weight: 600;
        color: var(--ijf-text-color);
        box-shadow: 0 1px 4px rgba(0, 0, 0, 0.05);
        margin-top: 0.2rem;
        font-family: 'Inter', sans-serif;
        letter-spacing: 0.01em;
    }}

    .ijf-pwa-install-slot {{
        display: none;
        align-items: center;
        justify-content: center;
        margin-top: 0.25rem;
    }}
    .ijf-pwa-install-btn {{
        display: inline-flex;
        align-items: center;
        justify-content: center;
        gap: 0.4rem;
        background-color: #0B1F3A;
        color: #F8FAFC;
        border: 1.5px solid #DAB34C;
        border-radius: 999px;
        padding: 0.38rem 1.05rem;
        font-size: 0.84rem;
        font-weight: 600;
        font-family: 'Inter', sans-serif;
        cursor: pointer;
        box-shadow: 0 2px 6px rgba(11, 31, 58, 0.18);
        transition: transform 0.14s ease, background-color 0.14s ease, box-shadow 0.14s ease;
    }}
    .ijf-pwa-install-btn:hover {{
        background-color: #13315C;
        transform: translateY(-1px);
        box-shadow: 0 4px 10px rgba(11, 31, 58, 0.28);
    }}

    /* Campos selectbox desplegables sin fondo blanco - Estilo sobrio y acorde al tema */
    [data-testid="stSelectbox"] div[data-rac][role="group"],
    .react-aria-ComboBox div[data-rac][role="group"],
    .react-aria-ComboBox,
    .stSelectbox div[data-baseweb="select"] > div {{
        background-color: var(--surface-card-bg) !important;
        color: var(--ijf-text-color) !important;
        border: 1.5px solid var(--surface-card-border) !important;
        border-radius: 8px !important;
        transition: all 0.2s ease-in-out !important;
    }}
    
    [data-testid="stSelectbox"] div[data-rac][role="group"]:hover,
    .react-aria-ComboBox div[data-rac][role="group"]:hover,
    .stSelectbox div[data-baseweb="select"] > div:hover {{
        border-color: var(--ijf-blue-accent) !important;
        background-color: var(--surface-hover-bg) !important;
    }}
    .stSelectbox div[data-baseweb="select"] *,
    [data-testid="stSelectbox"] div[data-baseweb="select"] div {{
        color: var(--ijf-text-color) !important;
    }}
    
    [data-testid="stSelectbox"] input,
    .react-aria-ComboBox input {{
        background-color: transparent !important;
        color: var(--ijf-text-color) !important;
        font-weight: 500 !important;
        font-family: inherit !important;
    }}
    
    [data-testid="stSelectbox"] button[data-rac],
    .react-aria-ComboBox button {{
        background-color: transparent !important;
        color: var(--ijf-blue-accent) !important;
    }}
    
    [data-testid="stSelectbox"] svg,
    .react-aria-ComboBox svg {{
        color: var(--ijf-blue-accent) !important;
        fill: currentColor !important;
    }}
    
    /* Popover desplegable de opciones. La lista de BaseWeb se monta fuera de .stApp con el tema base de
       Streamlit (claro): se cubren el popover y TODOS sus contenedores para que nunca quede un fondo ajeno. */
    div[data-rac][role="listbox"],
    ul[role="listbox"],
    div[data-baseweb="popover"],
    div[data-baseweb="popover"] > div,
    div[data-baseweb="popover"] ul,
    div[data-baseweb="menu"] {{
        background-color: var(--surface-card-bg) !important;
        color: var(--ijf-text-color) !important;
        border: 1.5px solid var(--surface-card-border) !important;
        border-radius: 8px !important;
        box-shadow: 0 8px 24px rgba(0, 0, 0, 0.45) !important;
    }}
    
    div[data-rac][role="option"],
    li[role="option"] {{
        padding: 0.5rem 0.75rem !important;
        transition: background 0.15s ease !important;
    }}
    div[data-rac][role="option"],
    li[role="option"],
    li[role="option"] * {{
        background-color: var(--surface-card-bg) !important;
        color: var(--ijf-text-color) !important;
    }}
    
    div[data-rac][role="option"]:hover,
    div[data-rac][role="option"][data-focused="true"],
    div[data-rac][role="option"][aria-selected="true"],
    li[role="option"]:hover,
    li[role="option"]:hover *,
    li[aria-selected="true"],
    li[aria-selected="true"] * {{
        background-color: var(--surface-selected-bg) !important;
        color: var(--surface-selected-color) !important;
    }}
    li[role="option"][aria-disabled="true"],
    div[data-rac][role="option"][aria-disabled="true"] {{
        color: var(--surface-disabled-color) !important;
    }}

    [data-testid="stExpander"],
    [data-testid="stExpander"] details,
    [data-testid="stExpander"] details[open],
    [data-testid="stExpanderDetails"] {{
        background-color: var(--surface-expander-bg) !important;
        border-color: var(--surface-expander-border) !important;
        color: var(--ijf-text-color) !important;
    }}

    [data-testid="stExpander"] summary,
    [data-testid="stExpander"] details[open] > summary,
    [data-testid="stExpander"] summary:hover,
    [data-testid="stExpander"] summary:focus,
    [data-testid="stExpander"] summary:focus-visible,
    [data-testid="stExpander"] summary:active,
    [data-testid="stExpander"] details[open] > summary:hover,
    [data-testid="stExpander"] details[open] > summary:focus,
    [data-testid="stExpander"] details[open] > summary:active {{
        background-color: var(--surface-card-bg) !important;
        color: var(--ijf-title-color) !important;
        border: none !important;
        outline: none !important;
        box-shadow: none !important;
    }}

    [data-testid="stExpander"] summary *,
    [data-testid="stExpander"] details[open] > summary *,
    [data-testid="stExpander"] summary:hover *,
    [data-testid="stExpander"] summary:focus *,
    [data-testid="stExpander"] summary:active *,
    [data-testid="stExpander"] details[open] > summary:hover *,
    [data-testid="stExpander"] details[open] > summary:focus * {{
        background-color: transparent !important;
        color: var(--ijf-title-color) !important;
    }}

    [data-testid="stSidebar"] [data-testid="stExpander"] summary,
    [data-testid="stSidebar"] [data-testid="stExpander"] details[open] > summary {{
        background-color: var(--surface-card-bg) !important;
        color: var(--ijf-title-color) !important;
    }}
    [data-testid="stSidebar"] [data-testid="stExpander"] summary p,
    [data-testid="stSidebar"] [data-testid="stExpander"] summary span,
    [data-testid="stSidebar"] [data-testid="stExpander"] summary div,
    [data-testid="stSidebar"] [data-testid="stExpander"] details[open] > summary p,
    [data-testid="stSidebar"] [data-testid="stExpander"] details[open] > summary span,
    [data-testid="stSidebar"] [data-testid="stExpander"] details[open] > summary div {{
        background-color: transparent !important;
        color: var(--ijf-title-color) !important;
    }}

    /* Subtemas colapsables exclusivos en Informacion y Documentacion */
    .subtopic-accordion {{
        margin-bottom: 0.45rem !important;
        border: 1px solid var(--surface-card-border) !important;
        border-radius: 6px !important;
        background-color: var(--surface-card-bg) !important;
        overflow: hidden !important;
        transition: all 0.2s ease !important;
    }}
    .subtopic-summary {{
        padding: 0.5rem 0.65rem !important;
        font-weight: 600 !important;
        font-size: 0.86rem !important;
        color: var(--ijf-title-color) !important;
        background-color: var(--surface-card-bg) !important;
        cursor: pointer !important;
        list-style: none !important;
        display: flex !important;
        align-items: center !important;
        justify-content: space-between !important;
        user-select: none !important;
    }}
    .subtopic-summary::-webkit-details-marker {{
        display: none !important;
    }}
    .subtopic-summary:hover {{
        background-color: var(--surface-hover-bg) !important;
        color: var(--surface-hover-color) !important;
    }}
    .subtopic-accordion[open] > .subtopic-summary {{
        background-color: var(--surface-hover-bg) !important;
        color: var(--surface-hover-color) !important;
        border-bottom: 1px solid var(--surface-card-border) !important;
    }}
    .subtopic-body {{
        padding: 0.65rem !important;
        font-size: 0.83rem !important;
        line-height: 1.55 !important;
        color: var(--ijf-subtitle-color) !important;
        background-color: transparent !important;
    }}
    .subtopic-body p,
    .subtopic-body span,
    .subtopic-body div,
    .subtopic-body li {{
        color: var(--ijf-subtitle-color) !important;
        line-height: 1.55 !important;
    }}
    .subtopic-body strong,
    .subtopic-body b {{
        color: var(--ijf-title-color) !important;
    }}
    .subtopic-download-btn {{
        display: block !important;
        width: 100% !important;
        text-align: center !important;
        padding: 0.45rem 0.6rem !important;
        background-color: var(--surface-card-bg) !important;
        color: var(--ijf-blue-accent) !important;
        border: 1px solid var(--ijf-blue-accent) !important;
        border-radius: 5px !important;
        font-weight: 600 !important;
        font-size: 0.82rem !important;
        text-decoration: none !important;
        margin: 0.5rem 0 !important;
        box-sizing: border-box !important;
        transition: background-color 0.2s ease !important;
    }}
    .subtopic-download-btn:hover {{
        background-color: var(--surface-hover-bg) !important;
    }}
    [data-testid="stChatMessage"] {{
        background-color: transparent !important;
        color: var(--ijf-text-color) !important;
    }}
    [data-testid="stChatMessageContent"] {{
        color: var(--ijf-text-color) !important;
    }}
    [data-testid="stChatMessage"] [data-testid="stMarkdownContainer"] p {{
        color: var(--ijf-text-color) !important;
        font-weight: 500 !important;
    }}
    [data-testid="stMarkdownContainer"] p,
    [data-testid="stMarkdownContainer"] span,
    [data-testid="stMarkdownContainer"] li,
    .stMarkdown p,
    .stMarkdown span,
    .stMarkdown li {{
        color: var(--ijf-text-color) !important;
    }}
    [data-testid="stCaptionContainer"] {{
        opacity: 1 !important;
    }}
    [data-testid="stCaptionContainer"],
    [data-testid="stCaptionContainer"] p,
    .stCaption,
    small {{
        color: var(--ijf-caption-color) !important;
        opacity: 1 !important;
        font-weight: 500 !important;
    }}
    button[data-baseweb="tab"] {{
        color: var(--ijf-caption-color) !important;
    }}
    button[data-baseweb="tab"][aria-selected="true"] {{
        color: var(--ijf-blue-accent) !important;
    }}
    [data-testid="stStatusWidget"] {{
        background-color: var(--surface-card-bg) !important;
        border: 1px solid var(--surface-card-border) !important;
        color: var(--ijf-text-color) !important;
    }}
    [data-testid="stStatusWidget"] summary {{
        color: var(--ijf-text-color) !important;
    }}

    /* Eliminacion de fondos blancos en botones secundarios y descargas */
    [data-testid="stDownloadButton"] button,
    [data-testid="stBaseButton-secondary"],
    button[kind="secondary"] {{
        background-color: var(--surface-card-bg) !important;
        color: var(--ijf-title-color) !important;
        border: 1.5px solid var(--surface-card-border) !important;
        border-radius: 8px !important;
        font-weight: 600 !important;
        transition: all 0.2s ease-in-out !important;
    }}
    [data-testid="stDownloadButton"] button:hover,
    [data-testid="stBaseButton-secondary"]:hover,
    button[kind="secondary"]:hover {{
        background-color: var(--surface-hover-bg) !important;
        border-color: var(--ijf-blue-accent) !important;
        color: var(--surface-hover-color) !important;
    }}
    [data-testid="stDownloadButton"] button p,
    [data-testid="stDownloadButton"] button span,
    [data-testid="stDownloadButton"] button div,
    [data-testid="stBaseButton-secondary"] p,
    [data-testid="stBaseButton-secondary"] span,
    [data-testid="stBaseButton-secondary"] div {{
        color: inherit !important;
    }}

    /* Titulos diferenciados en Informacion y Documentacion del Proyecto */
    .sidebar-doc-title {{
        color: var(--ijf-title-color) !important;
        font-size: 0.96rem !important;
        font-weight: 700 !important;
        margin-top: 0.6rem !important;
        margin-bottom: 0.35rem !important;
        display: flex !important;
        align-items: center !important;
        gap: 0.35rem !important;
        border-bottom: 1.5px solid rgba(96, 165, 250, 0.25) !important;
        padding-bottom: 0.25rem !important;
        letter-spacing: 0.01em !important;
    }}
    .sidebar-doc-body {{
        color: var(--ijf-subtitle-color) !important;
        font-size: 0.84rem !important;
        line-height: 1.55 !important;
        margin-bottom: 0.5rem !important;
    }}
    .sidebar-doc-body p,
    .sidebar-doc-body span,
    .sidebar-doc-body li {{
        color: var(--ijf-subtitle-color) !important;
        line-height: 1.55 !important;
    }}
    .sidebar-doc-body strong,
    .sidebar-doc-body b {{
        color: var(--ijf-title-color) !important;
        font-weight: 600 !important;
    }}

    /* Suavizado de parrafos largos en el sidebar para evitar fatiga visual */
    [data-testid="stSidebar"] [data-testid="stExpander"] p,
    [data-testid="stSidebar"] [data-testid="stExpander"] span {{
        color: var(--ijf-subtitle-color);
        line-height: 1.55;
    }}
    [data-testid="stSidebar"] [data-testid="stExpander"] strong,
    [data-testid="stSidebar"] [data-testid="stExpander"] b {{
        color: var(--ijf-title-color) !important;
    }}

    /* Tarjeta de Cuotas de IA Gratuita */
    .quota-info-card {{
        background: linear-gradient(135deg, rgba(37, 99, 235, 0.08) 0%, rgba(245, 158, 11, 0.10) 100%) !important;
        border: 1px solid var(--surface-card-border) !important;
        border-left: 3.5px solid var(--ijf-blue-accent) !important;
        padding: 0.75rem 0.85rem !important;
        border-radius: 8px !important;
        margin-top: 0.5rem !important;
        margin-bottom: 0.6rem !important;
        font-size: 0.78rem !important;
        line-height: 1.45 !important;
    }}
    .quota-info-title {{
        font-weight: 700 !important;
        font-size: 0.88rem !important;
        color: var(--ijf-title-color) !important;
        margin-bottom: 0.35rem !important;
        display: flex !important;
        align-items: center !important;
        gap: 0.35rem !important;
    }}
    .quota-info-body {{
        color: var(--ijf-subtitle-color) !important;
        font-size: 0.77rem !important;
        line-height: 1.45 !important;
    }}
    .quota-info-body b,
    .quota-info-body strong {{
        color: var(--ijf-text-color) !important;
    }}

    /* Métricas de Tokens y Tarjeta de Viabilidad API */
    .token-usage-pill {{
        display: inline-flex !important;
        align-items: center !important;
        gap: 0.45rem !important;
        background: var(--surface-card-bg) !important;
        border: 1px solid var(--surface-card-border) !important;
        border-left: 3.5px solid var(--ijf-blue-accent) !important;
        color: var(--ijf-subtitle-color) !important;
        font-size: 0.76rem !important;
        font-family: 'SF Mono', 'Fira Code', monospace !important;
        padding: 0.3rem 0.65rem !important;
        border-radius: 6px !important;
        margin-top: 0.5rem !important;
        margin-bottom: 0.35rem !important;
    }}
    .token-usage-card {{
        background: var(--surface-card-bg) !important;
        border: 1px solid var(--surface-card-border) !important;
        border-radius: 8px !important;
        padding: 0.75rem 0.85rem !important;
        margin-top: 0.6rem !important;
        margin-bottom: 0.6rem !important;
        font-size: 0.78rem !important;
        line-height: 1.45 !important;
    }}
    .token-viability-badge {{
        display: inline-block !important;
        background: rgba(16, 185, 129, 0.15) !important;
        color: #10b981 !important;
        border: 1px solid rgba(16, 185, 129, 0.3) !important;
        padding: 0.2rem 0.5rem !important;
        border-radius: 4px !important;
        font-weight: 700 !important;
        font-size: 0.75rem !important;
        margin-bottom: 0.4rem !important;
    }}
    .token-projection-table {{
        width: 100% !important;
        border-collapse: collapse !important;
        font-size: 0.75rem !important;
        margin-top: 0.4rem !important;
    }}
    .token-projection-table th, .token-projection-table td {{
        padding: 0.25rem 0.4rem !important;
        border-bottom: 1px solid var(--surface-card-border) !important;
        text-align: left !important;
        color: var(--ijf-text-color) !important;
    }}
    .token-projection-table th {{
        color: var(--ijf-title-color) !important;
        font-weight: 600 !important;
    }}

    /* Eliminacion de fondos blancos en cajas de alerta e informativas (st.info, Guia Rapida) */
    [data-testid="stAlert"],
    [data-testid="stAlertContainer"],
    .stAlert,
    .stAlert > div {{
        background-color: var(--kun-bg) !important;
        border: 1px solid var(--kun-border) !important;
        color: var(--ijf-text-color) !important;
        border-radius: 8px !important;
    }}
    [data-testid="stAlert"] p,
    [data-testid="stAlert"] span,
    [data-testid="stAlert"] li,
    [data-testid="stAlertContainer"] p,
    [data-testid="stAlertContainer"] span,
    [data-testid="stAlertContainer"] li,
    [data-testid="stAlertContainer"] div,
    .stAlert p,
    .stAlert span,
    .stAlert li {{
        color: var(--ijf-text-color) !important;
    }}
    [data-testid="stAlertContainer"] svg,
    .stAlert svg {{
        color: var(--ijf-blue-accent) !important;
        fill: currentColor !important;
    }}
</style>
""", unsafe_allow_html=True)

st.markdown("""
<style>
    .status-badge-connected {
        background-color: var(--status-conn-bg);
        color: var(--status-conn-color) !important;
        border: 1px solid var(--status-conn-border);
        padding: 0.2rem 0.5rem;
        border-radius: 9999px;
        font-size: 0.75rem;
        font-weight: 600;
        display: inline-block;
    }
    .status-badge-offline {
        background-color: var(--status-off-bg);
        color: var(--status-off-color) !important;
        border: 1px solid var(--status-off-border);
        padding: 0.2rem 0.5rem;
        border-radius: 9999px;
        font-size: 0.75rem;
        font-weight: 600;
        display: inline-block;
    }
    .kun-card {
        border-left: 3px solid var(--ijf-blue-accent);
        border-top: 1px solid var(--kun-border);
        border-right: 1px solid var(--kun-border);
        border-bottom: 1px solid var(--kun-border);
        background-color: var(--kun-bg);
        padding: 0.6rem;
        border-radius: 0 6px 6px 0;
        margin-bottom: 0.4rem;
        font-size: 0.85rem;
        color: var(--text-color);
    }
    [data-testid="stMetricValue"] {
        font-size: 1.15rem !important;
        font-weight: 700 !important;
        color: var(--ijf-metric-val) !important;
    }
    [data-testid="stMetricLabel"] {
        font-size: 0.75rem !important;
        font-weight: 600 !important;
        color: var(--ijf-metric-lbl) !important;
    }
    [data-testid="stSidebar"] [data-testid="stVerticalBlock"] > div {
        padding-top: 0.15rem !important;
        padding-bottom: 0.15rem !important;
    }
    .element-container {
        margin-bottom: 0.4rem !important;
    }
    /* Banner y Contenedor Resaltado para Ayúdanos a Mejorar (Feedback) */
    .feedback-highlight-banner {
        margin-top: 1.15rem;
        margin-bottom: 0.45rem;
        padding: 0.85rem 1.1rem;
        border-radius: 8px;
        background: linear-gradient(135deg, rgba(37, 99, 235, 0.08) 0%, rgba(245, 158, 11, 0.09) 100%);
        border: 1.5px dashed var(--ijf-blue-accent);
        display: flex;
        flex-direction: column;
        gap: 0.25rem;
    }
    .feedback-highlight-badge {
        font-family: 'Outfit', sans-serif;
        font-size: 0.92rem;
        font-weight: 700;
        color: var(--ijf-blue-accent);
        display: flex;
        align-items: center;
        gap: 0.4rem;
    }
    .feedback-highlight-text {
        font-size: 0.82rem;
        color: var(--ijf-text-color);
        line-height: 1.45;
        opacity: 0.92;
    }
    .quota-info-card {
        background: linear-gradient(135deg, rgba(37, 99, 235, 0.06) 0%, rgba(245, 158, 11, 0.08) 100%);
        border: 1px solid var(--surface-card-border);
        border-left: 3px solid var(--ijf-blue-accent);
        padding: 0.65rem 0.8rem;
        border-radius: 6px;
        margin-top: 0.5rem;
        margin-bottom: 0.6rem;
        font-size: 0.78rem;
        line-height: 1.45;
    }
    .quota-info-title {
        font-weight: 700;
        color: var(--ijf-title-color);
        margin-bottom: 0.25rem;
        display: flex;
        align-items: center;
        gap: 0.35rem;
    }
    .quota-info-body {
        color: var(--ijf-subtitle-color);
        font-size: 0.75rem;
    }
    .origin-badge {
        border-radius: 6px;
        padding: 0.45rem 0.8rem;
        margin-bottom: 0.6rem;
        font-size: 0.8rem;
        border: 1px solid var(--status-off-border);
        border-left-width: 4px;
    }
    .origin-badge.origin-llm { border-left-color: #3B82F6; }
    .origin-badge.origin-local { border-left-color: #10B981; }
    .origin-badge.origin-aclaracion { border-left-color: #F59E0B; }
    .origin-badge.origin-sin_respuesta { border-left-color: #EF4444; }
    .sub-answer {
        border: 1px solid var(--status-off-border);
        border-left-width: 4px;
        border-radius: 6px;
        padding: 0.45rem 0.8rem;
        margin-bottom: 0.45rem;
    }
    .sub-answer .verdict-tag { font-weight: 700; }
    .sub-answer .verdict-sep { opacity: 0.7; }
    .sub-answer.verdict-si { border-left-color: #10B981; }
    .sub-answer.verdict-no { border-left-color: #EF4444; }
    .sub-answer.verdict-condicional { border-left-color: #F59E0B; }
    .sub-answer.verdict-sin-respaldo { border-left-color: #9CA3AF; }
    .scenario-card {
        border: 1px solid var(--status-off-border);
        border-left-width: 4px;
        border-radius: 6px;
        padding: 0.55rem 0.85rem;
        margin-bottom: 0.55rem;
    }
    .scenario-card.scenario-supported { border-left-color: #2563EB; }
    .scenario-card.scenario-unsupported { border-left-color: #9CA3AF; }
    .scenario-header { font-weight: 700; margin-bottom: 0.2rem; }
    .scenario-condition { font-size: 0.83rem; opacity: 0.85; margin-bottom: 0.3rem; }
    .scenario-citations { margin-top: 0.35rem; font-size: 0.82rem; }
    .local-fallback-banner {
        background-color: var(--status-off-bg);
        border: 1px solid var(--status-off-border);
        border-left: 4px solid var(--status-off-color);
        border-radius: 6px;
        padding: 0.65rem 0.9rem;
        margin-bottom: 0.75rem;
        font-size: 0.82rem;
        line-height: 1.45;
    }
    .local-fallback-header {
        font-weight: 700;
        color: var(--status-off-color);
        display: flex;
        align-items: center;
        gap: 0.35rem;
        margin-bottom: 0.2rem;
    }
    .local-fallback-desc {
        color: var(--ijf-text-color);
        font-size: 0.8rem;
        opacity: 0.95;
    }

    .tier1-box {
        background-color: var(--ijf-tier1-bg);
        border-left: 4px solid var(--ijf-tier1-border);
        border-top: 1px solid var(--ijf-tier1-outline);
        border-right: 1px solid var(--ijf-tier1-outline);
        border-bottom: 1px solid var(--ijf-tier1-outline);
        padding: 14px 18px;
        border-radius: 6px;
        margin-bottom: 14px;
        font-size: 1.05rem;
        line-height: 1.55;
        color: var(--ijf-text-color) !important;
    }
        /* Bloque Independiente de Evidencias Normativas */
    .normative-evidence-container {
        margin-top: 1.1rem;
        margin-bottom: 1.2rem;
    }
    .evidence-section-header {
        display: flex;
        align-items: center;
        justify-content: space-between;
        margin-top: 0.8rem;
        margin-bottom: 0.25rem;
        padding-bottom: 0.35rem;
        border-bottom: 1px solid var(--surface-card-border);
    }
    .evidence-section-title {
        font-family: 'Outfit', sans-serif;
        font-size: 0.96rem;
        font-weight: 700;
        color: var(--ijf-text-color);
        letter-spacing: -0.01em;
    }
    .evidence-section-subtitle {
        font-size: 0.78rem;
        color: var(--ijf-subtitle-color);
        margin-bottom: 0.7rem;
    }
    .normative-evidence-card {
        background-color: var(--surface-card-bg);
        border: 1px solid var(--surface-card-border);
        border-left: 4px solid var(--ijf-blue-accent);
        border-radius: 8px;
        padding: 0.75rem 0.95rem;
        margin-bottom: 0.5rem;
        box-shadow: 0 1px 3px rgba(0, 0, 0, 0.04);
    }
    .evidence-card-header {
        display: flex;
        flex-wrap: wrap;
        align-items: center;
        gap: 0.4rem;
        margin-bottom: 0.35rem;
    }
    .evidence-badge-art {
        background-color: var(--ijf-tier1-bg);
        color: var(--ijf-blue-accent) !important;
        border: 1px solid var(--ijf-tier1-outline);
        padding: 0.15rem 0.45rem;
        border-radius: 4px;
        font-size: 0.78rem;
        font-weight: 700;
    }
    .evidence-badge-page {
        background-color: var(--surface-expander-bg);
        color: var(--ijf-text-color) !important;
        border: 1px solid var(--surface-card-border);
        padding: 0.15rem 0.45rem;
        border-radius: 4px;
        font-size: 0.78rem;
        font-weight: 600;
    }
    .evidence-badge-edition {
        background-color: var(--surface-expander-bg);
        color: var(--ijf-subtitle-color) !important;
        border: 1px solid var(--surface-card-border);
        padding: 0.15rem 0.45rem;
        border-radius: 4px;
        font-size: 0.72rem;
        font-weight: 600;
    }
    .evidence-badge-verified {
        background-color: var(--status-conn-bg);
        color: var(--status-conn-color) !important;
        border: 1px solid var(--status-conn-border);
        padding: 0.15rem 0.45rem;
        border-radius: 4px;
        font-size: 0.74rem;
        font-weight: 600;
    }
    .tier1-title {
        font-size: 0.95rem;
        font-weight: 700;
        margin-bottom: 0.45rem;
        color: var(--ijf-text-color) !important;
    }
    .evidence-card-title {
        font-size: 0.88rem;
        font-weight: 600;
        color: var(--ijf-text-color);
        margin-bottom: 0.3rem;
    }
    .normative-quote-box {
        background-color: var(--ijf-tier1-bg);
        border-left: 3px solid var(--ijf-blue-accent);
        padding: 0.45rem 0.75rem;
        border-radius: 0 5px 5px 0;
        font-size: 0.84rem;
        line-height: 1.45;
        color: var(--ijf-text-color) !important;
        margin-top: 0.3rem;
        margin-bottom: 0.2rem;
        font-style: italic;
    }
    .normative-context-box {
        background-color: var(--surface-expander-bg);
        border-left: 3px solid var(--surface-card-border);
        padding: 0.45rem 0.75rem;
        border-radius: 0 5px 5px 0;
        font-size: 0.84rem;
        line-height: 1.45;
        color: var(--ijf-text-color) !important;
        margin-top: 0.3rem;
        margin-bottom: 0.2rem;
    }
    .quote-type-label {
        font-size: 0.72rem;
        font-weight: 700;
        text-transform: uppercase;
        letter-spacing: 0.03em;
        color: var(--ijf-subtitle-color) !important;
        margin-bottom: 0.25rem;
        font-style: normal;
    }
    .audit-panel-grid {
        display: grid;
        grid-template-columns: repeat(auto-fit, minmax(200px, 1fr));
        gap: 0.6rem;
        margin-bottom: 0.75rem;
        font-size: 0.82rem;
    }
    .audit-panel-item {
        background-color: var(--surface-card-bg);
        border: 1px solid var(--surface-card-border);
        border-radius: 6px;
        padding: 0.5rem 0.75rem;
    }
    .audit-panel-label {
        font-size: 0.70rem;
        font-weight: 600;
        color: var(--ijf-subtitle-color);
        text-transform: uppercase;
        letter-spacing: 0.03em;
        margin-bottom: 0.2rem;
    }
    .audit-panel-value {
        font-size: 0.82rem;
        font-weight: 600;
        color: var(--ijf-text-color);
    }

    .active-query-card {
        background-color: rgba(234, 179, 8, 0.08) !important;
        border-left: 5px solid #eab308 !important;
        border-right: 1px solid rgba(234, 179, 8, 0.15) !important;
        border-top: 1px solid rgba(234, 179, 8, 0.15) !important;
        border-bottom: 1px solid rgba(234, 179, 8, 0.15) !important;
        padding: 1rem 1.25rem !important;
        border-radius: 0 8px 8px 0 !important;
        margin-bottom: 1.2rem !important;
        box-shadow: 0 4px 6px -1px rgba(0, 0, 0, 0.03) !important;
        color: var(--ijf-text-color) !important;
    }
    div[data-testid="stButton"] button {
        background-color: transparent;
        border: 1px solid var(--ijf-btn-border);
        border-radius: 9999px;
        padding: 0.4rem 0.85rem !important;
        text-align: center !important;
        color: var(--ijf-text-color) !important;
        font-family: 'Inter', sans-serif;
        font-size: 0.85rem;
        line-height: 1.3;
        white-space: nowrap;
        display: block;
        width: 100%;
        cursor: pointer;
        transition: all 0.2s ease;
        opacity: 0.85;
    }
    div[data-testid="stButton"] button p {
        margin: 0;
        text-align: center !important;
    }
    div[data-testid="stButton"] button:hover {
        opacity: 1;
    }
    div[data-testid="stButton"] button:active {
        background-color: var(--surface-selected-bg) !important;
        color: var(--surface-selected-color) !important;
    }
    /* Estilos específicos para píldoras interactivas de citas normativas */
    .citation-container {
        display: flex;
        flex-wrap: wrap;
        gap: 8px;
        margin-top: 10px;
        margin-bottom: 14px;
        align-items: center;
    }
    .citation-title-label {
        font-size: 0.82rem;
        font-weight: 700;
        color: var(--ijf-cit-label);
        margin-right: 6px;
        display: inline-flex;
        align-items: center;
        gap: 4px;
    }
    .pdf-viewer-header {
        background: linear-gradient(135deg, #1e3a8a 0%, #2563eb 100%);
        color: white;
        padding: 10px 14px;
        border-radius: 8px 8px 0 0;
        display: flex;
        justify-content: space-between;
        align-items: center;
        font-size: 0.9rem;
        font-weight: 600;
        box-shadow: 0 2px 4px rgba(0,0,0,0.1);
    }
    @media (max-width: 768px) {
        .block-container {
            padding-left: 0.8rem !important;
            padding-right: 0.8rem !important;
        }
        .stMarkdown h1,
        .stMarkdown h2,
        .stMarkdown h3,
        .stMarkdown h4,
        .stMarkdown h5,
        .stMarkdown h6 {
            font-size: 1rem !important;
            font-weight: 600 !important;
            line-height: 1.3 !important;
            margin-top: 0.75rem !important;
            margin-bottom: 0.5rem !important;
        }
    }
    .stMarkdown h1,
    .stMarkdown h2,
    .stMarkdown h3,
    .stMarkdown h4,
    .stMarkdown h5,
    .stMarkdown h6 {
        font-weight: 600 !important;
        line-height: 1.35 !important;
    }
    .stMarkdown h1 { font-size: 1.4rem !important; }
    .stMarkdown h2 { font-size: 1.2rem !important; }
    .stMarkdown h3 { font-size: 1.05rem !important; }

    /* Historial de consultas: tarjetas por registro (texto y fondo siempre con tokens del tema activo) */
    .history-card-header {
        display: flex;
        flex-wrap: wrap;
        align-items: baseline;
        justify-content: space-between;
        gap: 0.25rem 0.75rem;
        margin-bottom: 0.35rem;
    }
    /* Mas especificas que "[data-testid=stMarkdownContainer] span", que fija el color de texto general */
    [data-testid="stMarkdownContainer"] span.history-card-title {
        font-weight: 700;
        font-size: 0.95rem;
        color: var(--ijf-title-color) !important;
    }
    [data-testid="stMarkdownContainer"] span.history-card-meta {
        font-size: 0.76rem;
        color: var(--ijf-subtitle-color) !important;
    }
    .history-section-label {
        font-size: 0.7rem;
        font-weight: 700;
        letter-spacing: 0.06em;
        text-transform: uppercase;
        color: var(--ijf-subtitle-color) !important;
        margin: 0.55rem 0 0.2rem 0;
    }
    .history-question {
        color: var(--ijf-text-color) !important;
        font-size: 0.92rem;
        line-height: 1.45;
        margin-bottom: 0.4rem;
        overflow-wrap: anywhere;
    }
    /* Pregunta del usuario como texto literal (citation_render.plain_text_html): mismo aspecto que el parrafo
       anterior, altura segun el contenido y ajuste de palabras/URL largas sin scroll horizontal (movil incluido). */
    .user-text {
        color: var(--ijf-text-color) !important;
        font-weight: 500;
        font-size: inherit;
        line-height: 1.6;
        white-space: normal;
        overflow-wrap: anywhere;
        word-break: break-word;
        height: auto;
        max-width: 100%;
        overflow: visible;
    }
    [data-testid="stChatMessageContent"] {
        min-width: 0;
    }
</style>
""", unsafe_allow_html=True)
st.markdown(f"<style>{_cr.CSS}</style>", unsafe_allow_html=True)

def get_base64_logo(path):
    if os.path.exists(path):
        try:
            with open(path, "rb") as f:
                return base64.b64encode(f.read()).decode('utf-8')
        except Exception:
            return None
    return None

LOCAL_PDF_PATH = os.path.join(
    os.path.dirname(os.path.abspath(__file__)),
    "data", "raw", "sor_2026_08_rebuild", "IJF_Sport_and_Organisation_Rules_2026_08_14.pdf"
)

def _active_pdf_doc() -> dict:
    """Resuelve metadatos y ruta en disco del documento PDF activo en el visor."""
    doc_id = st.session_state.get("pdf_doc_id") or _cr.PRIMARY_DOC_ID
    entry = _cr.resolve_document_entry(doc_id)
    path = entry.get("path") or ""
    if not path or not os.path.exists(path):
        path = LOCAL_PDF_PATH
        if not entry.get("doc_id"):
            entry["doc_id"] = _cr.PRIMARY_DOC_ID
    entry["path"] = path
    return entry


@st.cache_data(max_entries=128)
def get_pdf_page_base64(page_number: int, pdf_path: str = LOCAL_PDF_PATH) -> str:
    """Extracts a single page from the local PDF document and returns it as a base64 string."""
    try:
        target_path = pdf_path or LOCAL_PDF_PATH
        if not os.path.exists(target_path):
            return ""
        reader = pypdf.PdfReader(target_path)
        idx = max(0, min(len(reader.pages) - 1, page_number - 1))
        writer = pypdf.PdfWriter()
        writer.add_page(reader.pages[idx])
        buf = io.BytesIO()
        writer.write(buf)
        return base64.b64encode(buf.getvalue()).decode('utf-8')
    except Exception as e:
        print(f"Error extracting PDF page {page_number}: {e}")
        return ""


# --- Busqueda en todo el documento -------------------------------------------------------------------------------
# El visor carga una sola pagina (base64) porque el PDF del CDN no admite CORS; por eso la busqueda en el documento
# completo se resuelve aqui, sobre el texto del PDF local, y el visor solo resalta la coincidencia en la pagina actual.
def _norm_search(s: str) -> str:
    """Minusculas, sin acentos (NFKD) y con espacios colapsados. Debe coincidir con normTxt() del visor."""
    s = unicodedata.normalize("NFKD", s or "")
    s = "".join(ch for ch in s if not unicodedata.combining(ch))
    return re.sub(r"\s+", " ", s).lower().strip()


@st.cache_data(show_spinner=False)
def _pdf_page_texts(pdf_path: str = LOCAL_PDF_PATH) -> list:
    try:
        target_path = pdf_path or LOCAL_PDF_PATH
        if not os.path.exists(target_path):
            return []
        reader = pypdf.PdfReader(target_path)
        return [_norm_search(p.extract_text() or "") for p in reader.pages]
    except Exception as e:
        print(f"Error extracting PDF text: {e}")
        return []


def _pdf_page_count(pdf_path: str = LOCAL_PDF_PATH) -> int:
    return len(_pdf_page_texts(pdf_path))


USER_GUIDE_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "docs", "guides",
                               "IJF_SOR_Assistant_Guia_Usuario.pdf")
USER_GUIDE_FILENAME = f"IJF_SOR_Assistant_Guia_de_uso_v{APP_VERSION}.pdf"


@st.cache_data(show_spinner=False)
def _user_guide_pdf() -> bytes:
    """Guia de uso en PDF para la descarga de la barra lateral; vacio si falta el archivo."""
    try:
        with open(USER_GUIDE_PATH, "rb") as f:
            return f.read()
    except OSError:
        return b""


def _pdf_reset_search(clear_input: bool = False):
    st.session_state.pdf_search_term = ""
    st.session_state.pdf_matches = []
    st.session_state.pdf_match_idx = 0
    st.session_state.pdf_search_status = ""
    st.session_state.pdf_active_match = 0
    if clear_input:
        st.session_state.pdf_search_input = ""


def _pdf_goto_match(idx: int):
    matches = st.session_state.get("pdf_matches") or []
    if not matches:
        return
    idx %= len(matches)
    page, k = matches[idx]
    st.session_state.pdf_match_idx = idx
    st.session_state.pdf_page = page
    st.session_state.pdf_active_match = k
    st.session_state.pdf_article = ""  # la pagina ya no es la de una norma citada
    st.session_state.pdf_visible = True


def _pdf_search_submit():
    q = (st.session_state.get("pdf_search_input") or "").strip()
    _pdf_reset_search()
    if not q:
        return
    nq = _norm_search(q)
    st.session_state.pdf_search_term = q
    if len(nq) < 2:
        st.session_state.pdf_search_status = "short"
        return
    texts = _pdf_page_texts(_active_pdf_doc()["path"])
    if not texts:
        st.session_state.pdf_search_status = "unavailable"
        return
    matches = []
    for pi, txt in enumerate(texts):
        matches.extend((pi + 1, k) for k in range(txt.count(nq)))
    st.session_state.pdf_matches = matches
    if matches:
        st.session_state.pdf_search_status = "ok"
        st.session_state.pdf_quote = ""
        _pdf_goto_match(0)
    else:
        st.session_state.pdf_search_status = "none"


def _pdf_search_step(delta: int):
    _pdf_goto_match(st.session_state.get("pdf_match_idx", 0) + delta)


def _pdf_set_page(page: int):
    total = _pdf_page_count(_active_pdf_doc()["path"]) or 1
    new_page = max(1, min(total, int(page)))
    if new_page != st.session_state.get("pdf_page"):
        # Navegacion manual: se sale de la pagina de la norma citada (su etiqueta y su cita dejan de aplicar).
        st.session_state.pdf_article = ""
        st.session_state.pdf_quote = ""
    st.session_state.pdf_page = new_page
    st.session_state.pdf_active_match = 0


def _pdf_page_input_changed():
    _pdf_set_page(st.session_state.get("pdf_page_input") or 1)


def _render_pdf_search_panel():
    """Busqueda en todo el documento (Enter o boton), navegacion entre coincidencias y entre paginas."""
    with st.form("pdf_search_form", clear_on_submit=False, border=False):
        st.text_input(t("pdf_doc_search_placeholder", lang), key="pdf_search_input",
                      placeholder=t("pdf_doc_search_placeholder", lang), label_visibility="collapsed")
        c_go, c_clr = st.columns(2)
        with c_go:
            st.form_submit_button(t("pdf_doc_search_btn", lang), on_click=_pdf_search_submit, use_container_width=True)
        with c_clr:
            st.form_submit_button(t("pdf_doc_search_clear", lang), on_click=_pdf_reset_search, args=(True,),
                                  use_container_width=True)

    status = st.session_state.get("pdf_search_status", "")
    matches = st.session_state.get("pdf_matches") or []
    if status == "ok" and matches:
        idx = st.session_state.get("pdf_match_idx", 0)
        st.caption(t("pdf_doc_search_results", lang, total=len(matches), pages=len({p for p, _ in matches}),
                     cur=idx + 1, page=matches[idx][0]))
        c_prev, c_next = st.columns(2)
        with c_prev:
            st.button(t("pdf_doc_search_prev", lang), key="pdf_match_prev", on_click=_pdf_search_step, args=(-1,),
                      use_container_width=True, disabled=len(matches) < 2)
        with c_next:
            st.button(t("pdf_doc_search_next", lang), key="pdf_match_next", on_click=_pdf_search_step, args=(1,),
                      use_container_width=True, disabled=len(matches) < 2)
    elif status == "none":
        st.warning(t("pdf_doc_search_none", lang, q=st.session_state.get("pdf_search_term", "")))
    elif status == "short":
        st.caption(t("pdf_doc_search_short", lang))
    elif status == "unavailable":
        st.warning(t("pdf_doc_search_unavailable", lang))

    total = _pdf_page_count(_active_pdf_doc()["path"])
    if total:
        cur = max(1, min(total, int(st.session_state.pdf_page or 1)))
        st.session_state.pdf_page_input = cur
        n_prev, n_in, n_next = st.columns([0.34, 0.32, 0.34], vertical_alignment="bottom")
        with n_prev:
            st.button(t("pdf_nav_prev_page", lang), key="pdf_page_prev", on_click=_pdf_set_page, args=(cur - 1,),
                      use_container_width=True, disabled=cur <= 1)
        with n_in:
            st.number_input(t("pdf_nav_page_label", lang), key="pdf_page_input", min_value=1, max_value=total,
                            step=1, on_change=_pdf_page_input_changed, label_visibility="collapsed")
        with n_next:
            st.button(t("pdf_nav_next_page", lang), key="pdf_page_next", on_click=_pdf_set_page, args=(cur + 1,),
                      use_container_width=True, disabled=cur >= total)


def render_pdf_viewer(pdf_url: str, initial_page: int = 1, search_quote: str = "", zoom_level: float = 1.0, height: int = 820, page_b64: str = "", lang: str = "es",
                      active_match: int = 0, total_pages: int = 0, search_mode: str = "quote"):
    """
    Renders an interactive embedded PDF viewer using PDF.js CDN with range streaming,
    canvas rendering, text layer selection, and automated citation query highlighting.
    Uses base64-encoded page data when available to bypass CDN CORS limitations.
    Fully localized according to active UI language.
    """
    safe_quote = html.escape(search_quote).replace("'", "\\'")
    viewer_title = "IJF SOR PDF Viewer" if lang == "en" else "Visor PDF SOR IJF"
    prev_btn_label = t("pdf_prev_btn", lang)
    prev_btn_title = t("pdf_prev_title", lang)
    page_prefix = t("pdf_page_prefix", lang)
    next_btn_label = t("pdf_next_btn", lang)
    next_btn_title = t("pdf_next_title", lang)
    zoom_out_title = t("pdf_zoom_out_title", lang)
    zoom_in_title = t("pdf_zoom_in_title", lang)
    zoom_fit_btn = t("pdf_zoom_fit_btn", lang)
    zoom_fit_title = t("pdf_zoom_fit_title", lang)
    search_placeholder = t("pdf_search_placeholder", lang)
    highlight_btn = t("pdf_highlight_btn", lang)
    badge_highlighted = t("pdf_badge_highlighted", lang)
    open_tab_btn = t("pdf_open_tab_btn", lang)
    open_tab_title = t("pdf_open_tab_title", lang)
    loading_text = t("pdf_loading_text", lang)
    badge_no_matches = t("pdf_badge_no_matches", lang).replace("'", "\\'")
    badge_matches_tpl = t("pdf_badge_matches", lang, matches="__N__").replace("'", "\\'")
    search_mode = "term" if search_mode == "term" else "quote"
    open_tab_html = (
        f'<a class="btn" href="{pdf_url}#page={initial_page}" target="_blank" rel="noopener noreferrer" '
        f'style="text-decoration: none;" title="{open_tab_title}">{open_tab_btn}</a>'
    ) if pdf_url else ""
    load_error_template = t("pdf_load_error", lang, url=pdf_url, num="'+pageNum+'").replace("'", "\\'")

    cur_theme = st.session_state.get("app_theme", "auto")
    pdf_light_vars = """
          --pdf-bg: #f8fafc;
          --pdf-color: #0f172a;
          --pdf-toolbar-bg: #ffffff;
          --pdf-toolbar-border: #e2e8f0;
          --pdf-btn-bg: #f1f5f9;
          --pdf-btn-color: #1e293b;
          --pdf-btn-border: #cbd5e1;
          --pdf-btn-hover-bg: #e2e8f0;
          --pdf-btn-hover-border: #94a3b8;
          --pdf-input-bg: #ffffff;
          --pdf-input-color: #0f172a;
          --pdf-input-border: #cbd5e1;
          --pdf-status-color: #64748b;
          --pdf-badge-bg: rgba(202, 138, 4, 0.15);
          --pdf-badge-color: #854d0e;
          --pdf-badge-border: #ca8a04;
          --pdf-container-bg: #e2e8f0;
    """
    pdf_dark_vars = """
          --pdf-bg: #0f172a;
          --pdf-color: #f8fafc;
          --pdf-toolbar-bg: #1e293b;
          --pdf-toolbar-border: #334155;
          --pdf-btn-bg: #334155;
          --pdf-btn-color: #f8fafc;
          --pdf-btn-border: #475569;
          --pdf-btn-hover-bg: #475569;
          --pdf-btn-hover-border: #64748b;
          --pdf-input-bg: #0f172a;
          --pdf-input-color: #f8fafc;
          --pdf-input-border: #475569;
          --pdf-status-color: #94a3b8;
          --pdf-badge-bg: rgba(234, 179, 8, 0.2);
          --pdf-badge-color: #fde047;
          --pdf-badge-border: #ca8a04;
          --pdf-container-bg: #0b0f19;
    """
    if cur_theme == "dark":
        pdf_theme_tokens = f":root {{\n{pdf_dark_vars}\n}}"
    elif cur_theme == "light":
        pdf_theme_tokens = f":root {{\n{pdf_light_vars}\n}}"
    else:
        pdf_theme_tokens = f"""
        :root {{
          {pdf_light_vars}
        }}
        @media (prefers-color-scheme: dark) {{
          :root {{
            {pdf_dark_vars}
          }}
        }}
        """

    viewer_html = f"""
    <!DOCTYPE html>
    <html lang="{lang}">
    <head>
      <meta charset="utf-8">
      <title>{viewer_title}</title>
      <script src="https://cdnjs.cloudflare.com/ajax/libs/pdf.js/3.11.174/pdf.min.js"></script>
      <link rel="stylesheet" href="https://cdnjs.cloudflare.com/ajax/libs/pdf.js/3.11.174/pdf_viewer.min.css">
      <style>
        * {{ box-sizing: border-box; margin: 0; padding: 0; }}
        {pdf_theme_tokens}
        body {{
          background-color: var(--pdf-bg);
          color: var(--pdf-color);
          font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, Helvetica, Arial, sans-serif;
          height: 100vh;
          display: flex;
          flex-direction: column;
          overflow: hidden;
        }}
        #toolbar {{
          background: var(--pdf-toolbar-bg);
          border-bottom: 1px solid var(--pdf-toolbar-border);
          padding: 8px 12px;
          display: flex;
          align-items: center;
          gap: 8px;
          flex-wrap: wrap;
          font-size: 0.85rem;
          user-select: none;
        }}
        .btn {{
          background: var(--pdf-btn-bg);
          color: var(--pdf-btn-color);
          border: 1px solid var(--pdf-btn-border);
          border-radius: 4px;
          padding: 4px 10px;
          cursor: pointer;
          font-weight: 500;
          font-size: 0.82rem;
          transition: background 0.15s, border-color 0.15s;
          display: inline-flex;
          align-items: center;
          justify-content: center;
          gap: 4px;
        }}
        .btn:hover {{
          background: var(--pdf-btn-hover-bg);
          border-color: var(--pdf-btn-hover-border);
        }}
        .btn-primary {{
          background: #2563eb;
          border-color: #3b82f6;
          color: #ffffff;
        }}
        .btn-primary:hover {{
          background: #1d4ed8;
          border-color: #2563eb;
        }}
        .btn:disabled {{
          opacity: 0.4;
          cursor: not-allowed;
        }}
        .input-page {{
          background: var(--pdf-input-bg);
          color: var(--pdf-input-color);
          border: 1px solid var(--pdf-input-border);
          border-radius: 4px;
          padding: 3px 6px;
          width: 52px;
          text-align: center;
          font-size: 0.85rem;
        }}
        #search-box {{
          background: var(--pdf-input-bg);
          color: var(--pdf-input-color);
          border: 1px solid var(--pdf-input-border);
          border-radius: 4px;
          padding: 3px 8px;
          font-size: 0.82rem;
          min-width: 140px;
          max-width: 220px;
        }}
        #status-bar {{
          font-size: 0.78rem;
          color: var(--pdf-status-color);
          margin-left: auto;
          display: flex;
          align-items: center;
          gap: 8px;
        }}
        #highlight-badge {{
          background: var(--pdf-badge-bg);
          color: var(--pdf-badge-color);
          border: 1px solid var(--pdf-badge-border);
          padding: 2px 6px;
          border-radius: 4px;
          font-size: 0.74rem;
          display: none;
        }}
        #viewer-container {{
          flex: 1;
          overflow: auto;
          display: flex;
          justify-content: center;
          align-items: flex-start;
          padding: 16px;
          background-color: var(--pdf-container-bg);
          position: relative;
        }}
        #canvas-wrapper {{
          position: relative;
          box-shadow: 0 10px 25px -5px rgba(0, 0, 0, 0.5), 0 8px 10px -6px rgba(0, 0, 0, 0.5);
          background: white;
          border-radius: 2px;
        }}
        #the-canvas {{
          display: block;
        }}
        .textLayer {{
          position: absolute;
          left: 0;
          top: 0;
          right: 0;
          bottom: 0;
          overflow: hidden;
          opacity: 0.8;
          line-height: 1.0;
          pointer-events: auto;
        }}
        .textLayer > span {{
          color: transparent;
          position: absolute;
          white-space: pre;
          cursor: text;
          transform-origin: 0% 0%;
        }}
        .highlight {{
          background-color: rgba(255, 230, 0, 0.45) !important;
          border-bottom: 2px solid #ca8a04;
          border-radius: 2px;
          color: transparent;
        }}
        .highlight.current {{
          background-color: rgba(249, 115, 22, 0.55) !important;
          outline: 2px solid #c2410c;
          border-bottom-color: #c2410c;
        }}
        #loading-overlay {{
          position: absolute;
          top: 0; left: 0; right: 0; bottom: 0;
          background: rgba(15, 23, 42, 0.75);
          display: flex;
          flex-direction: column;
          align-items: center;
          justify-content: center;
          gap: 10px;
          z-index: 100;
          font-size: 0.9rem;
          color: #93c5fd;
        }}
        .spinner {{
          width: 32px;
          height: 32px;
          border: 3px solid rgba(147, 197, 253, 0.2);
          border-top-color: #3b82f6;
          border-radius: 50%;
          animation: spin 0.8s linear infinite;
        }}
        @keyframes spin {{
          to {{ transform: rotate(360deg); }}
        }}
      </style>
    </head>
    <body>
      <div id="toolbar">
        <button class="btn" id="prev-btn" title="{prev_btn_title}">{prev_btn_label}</button>
        <span id="page-prefix">{page_prefix}</span>
        <input type="number" id="page-num" class="input-page" value="{initial_page}" min="1">
        <span id="page-count">/ ...</span>
        <button class="btn" id="next-btn" title="{next_btn_title}">{next_btn_label}</button>
        <div style="border-left: 1px solid #334155; height: 18px; margin: 0 4px;"></div>
        <button class="btn" id="zoom-out-btn" title="{zoom_out_title}">-</button>
        <span id="zoom-label" style="font-size: 0.78rem; min-width: 44px; text-align: center;">100%</span>
        <button class="btn" id="zoom-in-btn" title="{zoom_in_title}">+</button>
        <button class="btn" id="zoom-fit-btn" title="{zoom_fit_title}">{zoom_fit_btn}</button>
        <div style="border-left: 1px solid #334155; height: 18px; margin: 0 4px;"></div>
        <input type="text" id="search-box" placeholder="{search_placeholder}" value="{safe_quote}">
        <button class="btn btn-primary" id="search-btn">{highlight_btn}</button>
        <span id="highlight-badge">{badge_highlighted}</span>
        <div id="status-bar">
          {open_tab_html}
        </div>
      </div>
      <div id="viewer-container">
        <div id="loading-overlay">
          <div class="spinner"></div>
          <div id="loading-text">{loading_text}</div>
        </div>
        <div id="canvas-wrapper">
          <canvas id="the-canvas"></canvas>
          <div id="text-layer" class="textLayer"></div>
        </div>
      </div>

      <script>
        pdfjsLib.GlobalWorkerOptions.workerSrc = 'https://cdnjs.cloudflare.com/ajax/libs/pdf.js/3.11.174/pdf.worker.min.js';

        const pdfUrl = '{pdf_url}';
        let pdfDoc = null;
        let pageNum = {initial_page};
        let pageRendering = false;
        let pageNumPending = null;
        let scale = {zoom_level};
        let currentSearch = '{safe_quote}'.trim();
        const searchMode = '{search_mode}';
        const activeMatch = {int(active_match or 0)};
        const totalPages = {int(total_pages or 0)};
        const externalPage = {int(initial_page or 1)};

        const canvas = document.getElementById('the-canvas');
        const ctx = canvas.getContext('2d');
        const textLayerDiv = document.getElementById('text-layer');
        const canvasWrapper = document.getElementById('canvas-wrapper');
        const loadingOverlay = document.getElementById('loading-overlay');
        const loadingText = document.getElementById('loading-text');
        const pageNumInput = document.getElementById('page-num');
        const pageCountSpan = document.getElementById('page-count');
        const zoomLabel = document.getElementById('zoom-label');
        const highlightBadge = document.getElementById('highlight-badge');

        function showLoading(msg) {{
          loadingText.textContent = msg || 'Cargando...';
          loadingOverlay.style.display = 'flex';
        }}

        function hideLoading() {{
          loadingOverlay.style.display = 'none';
        }}

        function updateZoomLabel() {{
          zoomLabel.textContent = Math.round(scale * 100) + '%';
        }}

        function renderPage(num) {{
          pageRendering = true;
          showLoading('Renderizando página ' + pageNum + '...');
          pageNumInput.value = pageNum;

          pdfDoc.getPage(num).then(function(page) {{
            const viewport = page.getViewport({{ scale: scale }});
            canvas.height = viewport.height;
            canvas.width = viewport.width;
            canvasWrapper.style.width = viewport.width + 'px';
            canvasWrapper.style.height = viewport.height + 'px';

            textLayerDiv.innerHTML = '';
            textLayerDiv.style.setProperty('--scale-factor', viewport.scale);
            textLayerDiv.style.width = viewport.width + 'px';
            textLayerDiv.style.height = viewport.height + 'px';

            const renderContext = {{
              canvasContext: ctx,
              viewport: viewport
            }};
            const renderTask = page.render(renderContext);

            renderTask.promise.then(function() {{
              return page.getTextContent();
            }}).then(function(textContent) {{
              const textLayerFrag = document.createDocumentFragment();
              pdfjsLib.renderTextLayer({{
                textContentSource: textContent,
                container: textLayerDiv,
                viewport: viewport,
                textDivs: []
              }}).promise.then(function() {{
                pageRendering = false;
                hideLoading();
                highlightText();
                if (pageNumPending !== null) {{
                  renderPage(pageNumPending);
                  pageNumPending = null;
                }}
              }});
            }}).catch(function(err) {{
              console.error('Error en render:', err);
              pageRendering = false;
              hideLoading();
            }});
          }}).catch(function(err) {{
            console.error('Error al obtener página:', err);
            pageRendering = false;
            hideLoading();
          }});

          document.getElementById('prev-btn').disabled = (num <= 1);
          document.getElementById('next-btn').disabled = (num >= pdfDoc.numPages);
        }}

        function queueRenderPage(num) {{
          if (pageRendering) {{
            pageNumPending = num;
          }} else {{
            renderPage(num);
          }}
        }}

        function goToPage(n) {{
          if (!pdfDoc) return;
          let target = parseInt(n, 10);
          if (isNaN(target)) target = 1;
          if (target < 1) target = 1;
          if (target > pdfDoc.numPages) target = pdfDoc.numPages;
          pageNum = target;
          queueRenderPage(pageNum);
        }}

        // Normalizacion equivalente a _norm_search() en Python (minusculas, sin acentos, espacios colapsados),
        // conservando el indice del caracter original para resaltar exactamente el texto encontrado.
        function normWithMap(str) {{
          let out = '';
          const map = [];
          for (let i = 0; i < str.length; i++) {{
            let n = str[i].normalize('NFKD').replace(/[\\u0300-\\u036f]/g, '').toLowerCase();
            if (/\\s/.test(n)) n = ' ';
            for (const ch of n) {{
              if (ch === ' ' && (out.length === 0 || out.endsWith(' '))) continue;
              out += ch;
              map.push(i);
            }}
          }}
          return {{ out: out, map: map }};
        }}

        function clearHighlights() {{
          textLayerDiv.querySelectorAll('span.hl-wrap').forEach(sp => {{
            sp.textContent = sp.dataset.orig || sp.textContent;
            sp.classList.remove('hl-wrap');
          }});
          textLayerDiv.querySelectorAll('.highlight').forEach(el => el.classList.remove('highlight', 'current'));
        }}

        function showBadge(count) {{
          highlightBadge.style.display = 'inline-block';
          highlightBadge.textContent = count > 0 ? '{badge_matches_tpl}'.replace('__N__', count) : '{badge_no_matches}';
        }}

        function highlightTerm(query) {{
          const nq = normWithMap(query).out.trim();
          const hits = [];
          if (nq.length < 2) return hits;
          textLayerDiv.querySelectorAll('span').forEach(span => {{
            if (span.children.length) return;
            const orig = span.textContent || '';
            const nm = normWithMap(orig);
            const ranges = [];
            let from = 0;
            while (true) {{
              const j = nm.out.indexOf(nq, from);
              if (j < 0) break;
              ranges.push([nm.map[j], nm.map[j + nq.length - 1] + 1]);
              from = j + nq.length;
            }}
            if (!ranges.length) return;
            span.dataset.orig = orig;
            span.classList.add('hl-wrap');
            span.textContent = '';
            let last = 0;
            ranges.forEach(r => {{
              if (r[0] > last) span.appendChild(document.createTextNode(orig.slice(last, r[0])));
              const m = document.createElement('span');
              m.className = 'highlight';
              m.textContent = orig.slice(r[0], r[1]);
              span.appendChild(m);
              hits.push(m);
              last = r[1];
            }});
            if (last < orig.length) span.appendChild(document.createTextNode(orig.slice(last)));
          }});
          return hits;
        }}

        function highlightText() {{
          clearHighlights();
          const query = (document.getElementById('search-box').value || '').trim();
          if (!query) {{
            highlightBadge.style.display = 'none';
            return;
          }}

          if (searchMode === 'term') {{
            const hits = highlightTerm(query);
            showBadge(hits.length);
            if (hits.length) {{
              const cur = hits[Math.max(0, Math.min(activeMatch, hits.length - 1))];
              cur.classList.add('current');
              cur.scrollIntoView({{ behavior: 'smooth', block: 'center' }});
            }}
            return;
          }}

          // Normalizar tokens de búsqueda ignorando puntuación
          const cleanQuery = query.toLowerCase().replace(/[-.,/#!$%^&*;:{{}}=_`~()]/g, " ").replace(/\\s+/g, " ").trim();
          const tokens = cleanQuery.split(" ").filter(t => t.length >= 3);

          if (tokens.length === 0) {{
            showBadge(0);
            return;
          }}

          let matchesFound = 0;
          const spans = textLayerDiv.querySelectorAll('span');
          spans.forEach(span => {{
            const txt = (span.textContent || '').toLowerCase().replace(/[-.,/#!$%^&*;:{{}}=_`~()]/g, " ").replace(/\\s+/g, " ").trim();
            if (!txt) return;

            let isMatch = false;
            // 1. Coincidencia de subcadena exacta
            if (txt.includes(cleanQuery) || cleanQuery.includes(txt)) {{
              // Solo considerar si la coincidencia tiene una longitud sustantiva
              const overlap = Math.min(txt.length, cleanQuery.length);
              if (overlap >= 8) {{
                isMatch = true;
              }}
            }}

            // 2. Coincidencia estricta de tokens consecutivos o conjunto mayoritario (al menos 3 tokens o el 70% si son pocos)
            if (!isMatch) {{
              const hits = tokens.filter(tok => txt.includes(tok));
              const requiredHits = tokens.length <= 3 ? tokens.length : Math.max(3, Math.ceil(tokens.length * 0.6));
              if (hits.length >= requiredHits) {{
                isMatch = true;
              }}
            }}

            if (isMatch) {{
              span.classList.add('highlight');
              matchesFound++;
            }}
          }});

          showBadge(matchesFound);
          if (matchesFound > 0) {{
            const firstMatch = textLayerDiv.querySelector('.highlight');
            if (firstMatch) {{
              firstMatch.scrollIntoView({{ behavior: 'smooth', block: 'center' }});
            }}
          }}
        }}

        // Listeners de controles
        document.getElementById('prev-btn').addEventListener('click', function() {{
          if (pageNum <= 1) return;
          pageNum--;
          queueRenderPage(pageNum);
        }});

        document.getElementById('next-btn').addEventListener('click', function() {{
          if (!pdfDoc || pageNum >= pdfDoc.numPages) return;
          pageNum++;
          queueRenderPage(pageNum);
        }});

        pageNumInput.addEventListener('change', function() {{
          goToPage(this.value);
        }});

        pageNumInput.addEventListener('keydown', function(e) {{
          if (e.key === 'Enter') {{
            goToPage(this.value);
          }}
        }});

        document.getElementById('zoom-in-btn').addEventListener('click', function() {{
          scale = Math.min(3.0, scale + 0.15);
          updateZoomLabel();
          queueRenderPage(pageNum);
        }});

        document.getElementById('zoom-out-btn').addEventListener('click', function() {{
          scale = Math.max(0.5, scale - 0.15);
          updateZoomLabel();
          queueRenderPage(pageNum);
        }});

        document.getElementById('zoom-fit-btn').addEventListener('click', function() {{
          const containerWidth = document.getElementById('viewer-container').clientWidth - 40;
          if (pdfDoc && containerWidth > 200) {{
            pdfDoc.getPage(pageNum).then(function(page) {{
              const baseViewport = page.getViewport({{ scale: 1.0 }});
              scale = containerWidth / baseViewport.width;
              updateZoomLabel();
              queueRenderPage(pageNum);
            }});
          }}
        }});

        document.getElementById('search-btn').addEventListener('click', function() {{
          highlightText();
        }});

        document.getElementById('search-box').addEventListener('keydown', function(e) {{
          if (e.key === 'Enter') {{
            highlightText();
          }}
        }});

        // Carga inicial del documento: usar datos base64 locales de la página o streaming de URL
        const rawB64 = '{page_b64}';
        let loadSource = null;
        if (rawB64 && rawB64.length > 50) {{
          try {{
            const binaryString = window.atob(rawB64);
            const bytes = new Uint8Array(binaryString.length);
            for (let i = 0; i < binaryString.length; i++) {{
              bytes[i] = binaryString.charCodeAt(i);
            }}
            loadSource = {{
              data: bytes,
              cMapUrl: 'https://cdnjs.cloudflare.com/ajax/libs/pdf.js/3.11.174/cmaps/',
              cMapPacked: true
            }};
          }} catch(e) {{
            console.error('Error decodificando base64:', e);
          }}
        }}

        if (!loadSource) {{
          loadSource = {{
            url: pdfUrl,
            cMapUrl: 'https://cdnjs.cloudflare.com/ajax/libs/pdf.js/3.11.174/cmaps/',
            cMapPacked: true,
            enableXfa: true,
            disableAutoFetch: true,
            disableStream: false
          }};
        }}

        const loadingTask = pdfjsLib.getDocument(loadSource);

        loadingTask.promise.then(function(pdf) {{
          pdfDoc = pdf;
          // Modo de una sola pagina extraida: la navegacion y la busqueda en el documento se hacen con los
          // controles de la aplicacion (sobre todo el PDF); aqui solo se informa la pagina real mostrada.
          if (pdfDoc.numPages === 1 && totalPages > 1) {{
            ['prev-btn', 'next-btn', 'page-num', 'page-prefix', 'search-box', 'search-btn'].forEach(function(id) {{
              const el = document.getElementById(id);
              if (el) el.style.display = 'none';
            }});
            pageCountSpan.textContent = '{page_prefix} ' + externalPage + ' / ' + totalPages;
          }} else {{
            pageCountSpan.textContent = '/ ' + pdfDoc.numPages;
          }}
          updateZoomLabel();
          // Si estamos usando un PDF de una sola página extraída, renderizamos página 1 internamente
          const targetInternalPage = (pdfDoc.numPages === 1) ? 1 : pageNum;
          renderPage(targetInternalPage);
        }}).catch(function(error) {{
          console.error('Error al cargar documento PDF:', error);
          loadingText.innerHTML = '{load_error_template}';
        }});
      </script>
    </body>
    </html>
    """
    components.html(viewer_html, height=height, scrolling=False)


# Session state for internationalization and LLM provider configuration
if "ui_lang" not in st.session_state:
    st.session_state.ui_lang = "es"
if "llm_provider" not in st.session_state:
    st.session_state.llm_provider = os.environ.get("LLM_PROVIDER", "Gemini").capitalize()
if "fallback_policy" not in st.session_state:
    st.session_state.fallback_policy = "Automatic"
if "gemini_model" not in st.session_state:
    st.session_state.gemini_model = os.environ.get("GEMINI_MODEL", "gemini-flash-latest")
if "groq_model" not in st.session_state:
    st.session_state.groq_model = os.environ.get("GROQ_MODEL", "openai/gpt-oss-120b")

@st.cache_resource
def get_llm_manager(provider, fallback, g_model, q_model):
    fb_code = "automatic" if fallback in ("Automatic", "Automático") else "manual"
    return MultiProviderLLMManager(
        primary_provider=provider,
        fallback_policy=fb_code,
        gemini_model=g_model,
        groq_model=q_model
    )

llm_manager = get_llm_manager(
    st.session_state.llm_provider,
    st.session_state.fallback_policy,
    st.session_state.gemini_model,
    st.session_state.groq_model
)

@st.cache_resource
def get_rag_engine():
    brain_path = os.path.dirname(os.path.abspath(__file__))
    return RagEngine(brain_path, llm_manager=llm_manager)

try:
    engine = get_rag_engine()
    # Ensure current session LLM manager is injected
    engine.llm_manager = llm_manager
    if engine.is_2026_08 and engine.ada:
        engine.ada.llm_manager = llm_manager
    kg_metrics = engine.kg.get_metrics()
except Exception as e:
    st.error(f"Error initializing RAG Engine: {e}")
    st.stop()

provider_status = llm_manager.get_provider_status()
active_prov_info = provider_status["providers"].get(st.session_state.llm_provider, {})
is_connected = active_prov_info.get("available", False)

if "history" not in st.session_state:
    st.session_state.history = []
if "active_index" not in st.session_state:
    st.session_state.active_index = -1
if "query_to_run" not in st.session_state:
    st.session_state.query_to_run = None
if "pdf_doc_id" not in st.session_state:
    st.session_state.pdf_doc_id = _cr.PRIMARY_DOC_ID
if "pdf_doc_title" not in st.session_state:
    st.session_state.pdf_doc_title = ""
if "pdf_page" not in st.session_state:
    st.session_state.pdf_page = 1
if "pdf_quote" not in st.session_state:
    st.session_state.pdf_quote = ""
if "pdf_article" not in st.session_state:
    st.session_state.pdf_article = ""
if "pdf_visible" not in st.session_state:
    st.session_state.pdf_visible = True
if "pdf_zoom" not in st.session_state:
    st.session_state.pdf_zoom = 1.0

# Sidebar: 1) Idioma, 2) Tema, 3) Como usar el asistente, 4) Acerca del asistente (y guia PDF), 5) Disponibilidad, 6) Administracion.
with st.sidebar:
    lang = st.session_state.ui_lang

    # 1. Language Selection Widget (Español | English, Spanish as Default)
    lang_options = [("🇪🇸 Español", "es"), ("🇬🇧 English", "en")]
    cur_lang_idx = 0 if st.session_state.ui_lang == "es" else 1
    selected_lang_tuple = st.selectbox(
        t("lang_selector_label", st.session_state.ui_lang),
        options=lang_options,
        index=cur_lang_idx,
        format_func=lambda x: x[0],
        key="ui_language_selectbox",
        help="Selecciona el idioma de la interfaz / Select user interface language."
    )
    if selected_lang_tuple[1] != st.session_state.ui_lang:
        st.session_state.ui_lang = selected_lang_tuple[1]
        st.rerun()

    lang = st.session_state.ui_lang

    # Theme Selection Widget (Automático / Claro / Oscuro)
    theme_options = [
        ("Automático (Sistema)", "auto") if lang == "es" else ("Automatic (System)", "auto"),
        ("Claro", "light") if lang == "es" else ("Light", "light"),
        ("Oscuro", "dark") if lang == "es" else ("Dark", "dark")
    ]
    cur_theme_code = st.session_state.get("app_theme", "auto")
    theme_indices = {"auto": 0, "light": 1, "dark": 2}
    cur_theme_idx = theme_indices.get(cur_theme_code, 0)
    selected_theme_tuple = st.selectbox(
        "🎨 " + ("Tema / Theme:" if lang == "es" else "Theme / Tema:"),
        options=theme_options,
        index=cur_theme_idx,
        format_func=lambda x: x[0],
        key="ui_theme_selectbox",
        help="Selecciona la apariencia visual: Automático (Sistema), Claro u Oscuro." if lang == "es" else "Select visual theme: Automatic (System), Light or Dark."
    )
    if selected_theme_tuple[1] != st.session_state.get("app_theme", "auto"):
        st.session_state.app_theme = selected_theme_tuple[1]
        st.rerun()

    # Subtemas desplegables (exclusivos dentro de cada grupo). Textos en src/i18n; auditoria 2026-11-21.
    def _subtopics(group, items):
        return "".join(
            f'<details class="subtopic-accordion" name="{group}">'
            f'<summary class="subtopic-summary"><span>{title}</span><span>▾</span></summary>'
            f'<div class="subtopic-body">{body}</div></details>'
            for title, body in items)

    # 3. Como usar el asistente (lo primero que necesita el usuario)
    with st.expander(t("sidebar_howto_title", lang), expanded=False):
        st.markdown(_subtopics("howto_subtopics", [
            (t(f"sidebar_howto_{k}_title", lang), t(f"sidebar_howto_{k}_content", lang))
            for k in ("ask", "read", "abstain", "history", "notice")]), unsafe_allow_html=True)

    # 4. Acerca del asistente, con la descarga de la guia de uso v1.6.0 (docs/guides, rehecha el 2026-11-21).
    _edition = t("sidebar_rules_edition", lang)
    _sha256_upper = engine.config["source_sha256"].upper()
    _version_html = (
        f'{t("sidebar_version_rules", lang, edition=_edition)}<br>'
        f'{t("sidebar_version_engine", lang)}<br>'
        f'{t("sidebar_source_hash", lang)} '
        f'<code style="word-break:break-all;font-size:0.72rem;">{_sha256_upper}</code><br>'
        f'{t("sidebar_version_label", lang, version=APP_VERSION)}')
    with st.expander(t("sidebar_about_title", lang), expanded=False):
        st.markdown(_subtopics("about_subtopics", [
            (t("sidebar_about_project_title", lang), t("sidebar_about_project_content", lang)),
            (t("sidebar_sources_title", lang), t("sidebar_sources_content", lang, edition=_edition)),
            (t("sidebar_version_title", lang), _version_html),
            (t("sidebar_author_title", lang),
             re.sub(r"\*\*(.+?)\*\*", r"<b>\1</b>", t("sidebar_author_content", lang)).replace("\n\n", "<br>")),
        ]), unsafe_allow_html=True)
        _guide = _user_guide_pdf()
        if _guide:
            st.download_button(t("sidebar_guide_btn", lang), data=_guide, file_name=USER_GUIDE_FILENAME,
                               mime="application/pdf", help=t("sidebar_guide_help", lang, version=APP_VERSION),
                               use_container_width=True, key="sidebar_user_guide")

    # 5. Disponibilidad del servicio (sin proveedores ni cuotas: no ayudan a consultar)
    st.markdown(f"""<div class="quota-info-card">
<div class="quota-info-title">{t('availability_title', lang)}</div>
<div class="quota-info-body">{t('availability_desc', lang)}</div>
</div>""", unsafe_allow_html=True)

    st.write("---")

    # 6. EXPANDER: Administración y Novedades (Colapsado). El historial de consultas vive en la pestaña
    # "Historial de consultas" del área principal, no en la barra lateral.
    with st.expander(t("sidebar_admin_title", lang), expanded=False):
        if not is_admin_configured():
            st.warning(t("admin_not_configured", lang))
        else:
            if "admin_authenticated" not in st.session_state:
                st.session_state.admin_authenticated = False
            if "admin_token" not in st.session_state:
                st.session_state.admin_token = ""

            if not st.session_state.admin_authenticated:
                st.caption(t("admin_auth_caption", lang))
                with st.form(key="admin_login_form", clear_on_submit=False):
                    input_tok = st.text_input(
                        t("admin_token_label", lang),
                        type="password",
                        key="admin_token_input"
                    )
                    submit_tok = st.form_submit_button(t("admin_login_btn", lang), use_container_width=True)
                    if submit_tok:
                        if verify_admin_token(input_tok):
                            st.session_state.admin_authenticated = True
                            st.session_state.admin_token = input_tok.strip()
                            st.rerun()
                        else:
                            st.error(t("admin_auth_failed", lang))
            else:
                st.success("✓ Administrador autenticado" if lang == "es" else "✓ Administrator authenticated")
                if st.button(t("admin_logout_btn", lang), key="admin_logout_btn_sidebar", use_container_width=True):
                    st.session_state.admin_authenticated = False
                    st.session_state.admin_token = ""
                    st.rerun()

                st.write("---")
                metrics = get_feedback_metrics(st.session_state.admin_token)
                if metrics.get("success"):
                    st.markdown(f"**{t('admin_metrics_title', lang)}**")
                    col_m1, col_m2 = st.columns(2)
                    with col_m1:
                        st.metric(t("admin_total_feedback", lang), metrics.get("total", 0))
                    with col_m2:
                        st.metric(t("admin_recent_feedback", lang), metrics.get("recent_7d", 0))

                csv_ok, csv_str, csv_err = export_observations_csv(st.session_state.admin_token)
                if csv_ok and csv_str:
                    st.download_button(
                        label=t("admin_export_csv_btn", lang),
                        data=csv_str.encode("utf-8-sig"),
                        file_name="ijf_sor_novedades_registro.csv",
                        mime="text/csv",
                        use_container_width=True
                    )

                st.write("---")
                tipo_choices = ["TODOS"] + TIPOS_NOVEDAD
                filter_tp = st.selectbox(
                    t("admin_filter_type", lang),
                    tipo_choices,
                    key="admin_filter_tipo_select"
                )
                search_kw = st.text_input(
                    t("admin_search_label", lang),
                    key="admin_search_input"
                )

                obs_resp = list_observations_protected(
                    admin_token=st.session_state.admin_token,
                    tipo_filter=filter_tp if filter_tp != "TODOS" else None,
                    search_term=search_kw.strip() if search_kw else None
                )

                if not obs_resp.get("success"):
                    st.error(obs_resp.get("message", "Error de acceso"))
                else:
                    items = obs_resp.get("data", [])
                    st.caption(f"{t('admin_total_feedback', lang)}: {len(items)}")
                    if not items:
                        st.info(t("admin_no_records", lang))
                    else:
                        for rec in items:
                            r_id = rec.get("observation_id", "")
                            r_tp = rec.get("reason", "General")
                            r_ts = rec.get("timestamp", "")[:10]
                            with st.expander(f"📌 {r_id} — [{r_tp}] ({r_ts})", expanded=False):
                                st.markdown(f"**{t('admin_table_date', lang)}:** {rec.get('timestamp')}")
                                st.markdown(f"**{t('admin_filter_type', lang)}** `{r_tp}`")
                                st.markdown(_cr.plain_text_html(rec.get('context', {}).get('query', 'N/A'), t('admin_table_query', lang)), unsafe_allow_html=True)
                                st.markdown(_cr.plain_text_html(rec.get('user_comment', 'N/A'), t('admin_table_comment', lang)), unsafe_allow_html=True)
                                if rec.get('context', {}).get('response_summary'):
                                    _resp_lbl = "Respuesta" if lang == "es" else "Answer"
                                    st.markdown(f"**{_resp_lbl}:** {rec.get('context', {}).get('response_summary')[:300]}...")

                                att = rec.get("attachment")
                                if att and isinstance(att, dict) and att.get("relative_path"):
                                    fn = att.get("original_filename", "adjunto")
                                    sz_kb = round(att.get("size_bytes", 0) / 1024, 1)
                                    st.markdown(t("admin_attachment_available", lang, filename=fn, size_kb=sz_kb))
                                    ok_att, att_data, err_att = get_observation_attachment_bytes(
                                        admin_token=st.session_state.admin_token,
                                        relative_path=att["relative_path"]
                                    )
                                    if ok_att and att_data:
                                        st.download_button(
                                            label=t("admin_download_attachment_btn", lang),
                                            data=att_data,
                                            file_name=fn,
                                            key=f"dl_att_{r_id}",
                                            use_container_width=True
                                        )
                                    elif err_att:
                                        st.caption(f"⚠️ {err_att}")

                # Administración de Métricas de Uso (Protegido por Token Admin)
                st.write("---")
                st.markdown(f"**{t('admin_usage_management_title', lang)}**")
                adm_u = usage_tracker.get_metrics()
                col_adm1, col_adm2 = st.columns(2)
                with col_adm1:
                    st.metric(t("usage_total_queries", lang), f"{adm_u['total_queries']:,}")
                with col_adm2:
                    st.metric(t("usage_total_accumulated", lang), f"{adm_u['total_tokens']:,}")

                with st.expander("⚠️ " + t("admin_reset_metrics_btn", lang), expanded=False):
                    st.warning(t("admin_reset_metrics_warning", lang))
                    if st.button(t("admin_reset_metrics_btn", lang), key="admin_reset_usage_metrics_btn", type="primary", use_container_width=True):
                        usage_tracker.reset_metrics()
                        st.success(t("admin_reset_metrics_confirm", lang))
                        st.rerun()

    st.write("---")
    # Client-side Exclusive Accordion for Sidebar Expanders
    components.html("""
    <script>
    const doc = window.parent.document;
    function setupSidebarAccordion() {
        const sidebar = doc.querySelector('section[data-testid="stSidebar"]');
        if (!sidebar) return;
        
        // Prevent auto-translation of language selectbox
        const sel = sidebar.querySelector('[data-testid="stSelectbox"]');
        if (sel) {
            sel.setAttribute('translate', 'no');
            sel.classList.add('notranslate');
        }

        // Outer expanders mutual exclusion
        // Solo expanders de primer nivel: los anidados (p. ej. Reiniciar Estadisticas dentro de Administracion) no deben cerrar a su contenedor.
        const expanders = [...sidebar.querySelectorAll(':scope > div > div > div > details, [data-testid="stExpander"] > details')].filter((d) => !d.parentElement.closest('details'));
        expanders.forEach((targetExp) => {
            if (targetExp.dataset.hasAccordionListener) return;
            targetExp.dataset.hasAccordionListener = "true";
            targetExp.addEventListener('toggle', () => {
                if (targetExp.open) {
                    expanders.forEach((otherExp) => {
                        if (otherExp !== targetExp && otherExp.open) {
                            otherExp.removeAttribute('open');
                        }
                    });
                }
            });
        });

        // Inner subtopics mutual exclusion inside project info
        const subtopics = sidebar.querySelectorAll('.subtopic-accordion');
        subtopics.forEach((targetSub) => {
            if (targetSub.dataset.hasSubAccordionListener) return;
            targetSub.dataset.hasSubAccordionListener = "true";
            targetSub.addEventListener('toggle', () => {
                if (targetSub.open) {
                    subtopics.forEach((otherSub) => {
                        if (otherSub !== targetSub && otherSub.open) {
                            otherSub.removeAttribute('open');
                        }
                    });
                }
            });
        });
    }
    setupSidebarAccordion();
    setInterval(setupSidebarAccordion, 300);
    </script>
    """, height=0, width=0)



# Header (en un hueco reservado: se vuelve a dibujar tras registrar una consulta, sin rerun ni doble conteo)
_header_slot = st.empty()


def _render_header():
    with _header_slot.container():
        base64_logo = get_base64_logo(logo_path)
        cur_usage = usage_tracker.get_metrics()
        tot_q_display = f"{cur_usage['total_queries']:,}"
        llm_q_display = f"{cur_usage['queries_with_llm']:,}"
        loc_q_display = f"{cur_usage['queries_local']:,}"
        header_badge_html = f"""<div class="app-header-counter-badge">
            <span class="counter-badge-text">{t('header_queries_badge', lang, total=tot_q_display, llm=llm_q_display, local=loc_q_display)}</span>
        </div>"""
        pwa_install_html = _pwa.get_install_button_html(lang)

        if base64_logo:
            render_custom_html(f"""<style>
        .ijf-tooltip {{
            position: relative;
            display: inline-flex;
            align-items: center;
            cursor: default;
        }}
        .ijf-tooltip .ijf-tooltiptext {{
            visibility: hidden;
            background-color: var(--ijf-tooltip-bg);
            color: var(--ijf-tooltip-color);
            border: 1px solid var(--ijf-tooltip-border);
            text-align: left;
            padding: 0.5rem 0.8rem;
            border-radius: 6px;
            font-size: 0.78rem;
            font-family: 'Inter', sans-serif;
            white-space: nowrap;
            position: absolute;
            z-index: 999;
            top: 130%;
            left: 0;
            box-shadow: 0 4px 12px rgba(0,0,0,0.3);
        }}
        .ijf-tooltip:hover .ijf-tooltiptext {{
            visibility: visible;
        }}
        .ijf-help-icon {{
            width: 16px; height: 16px;
            background: var(--ijf-help-bg);
            border: 1px solid var(--ijf-title-color);
            border-radius: 50%;
            display: inline-flex;
            align-items: center;
            justify-content: center;
            font-size: 0.65rem;
            color: var(--ijf-title-color);
            font-weight: 700;
            margin-left: 0.5rem;
            font-family: 'Inter', sans-serif;
            flex-shrink: 0;
        }}
        </style>
        <div class="app-header-banner">
            <div style="display: flex; align-items: center; justify-content: center;">
                <img src="data:image/svg+xml;base64,{base64_logo}" class="app-header-logo" alt="IJF Logo" />
            </div>
            <div style="position: relative; display: inline-flex; align-items: center; justify-content: center; max-width: 100%;">
                <h2 class="app-main-title">{t('app_title', lang)}</h2>
                <div class="ijf-tooltip" style="position: absolute; right: -28px; top: 50%; transform: translateY(-50%);">
                    <div class="ijf-help-icon" style="margin-left: 0;">?</div>
                    <div class="ijf-tooltiptext" style="left: 50%; transform: translateX(-50%); top: 130%;">{t('header_tooltip', lang)}</div>
                </div>
            </div>
            {header_badge_html}
            {pwa_install_html}
        </div>""")
        else:
            render_custom_html(f"""<div class="app-header-banner">
            <h2 class="app-main-title">{t('app_title', lang)}</h2>
            {header_badge_html}
            {pwa_install_html}
        </div>""")


_render_header()
# Controlador PWA en documento principal (window.parent): beforeinstallprompt, guia iOS/Safari y auto-ocultado standalone.
components.html(_pwa.get_install_controller_js(lang), height=0, width=0)

# Handle user input
query_to_run = None

# Automatic execution from suggested query selection
if st.session_state.get("auto_run_query"):
    query_to_run = st.session_state.pop("auto_run_query").strip()

# Check if a suggestion was selected to prefill or run
default_input_val = ""
if st.session_state.get("prefill_query"):
    default_input_val = st.session_state.pop("prefill_query")

# Chat input for manual queries (any free inquiry permitted)
with st.container():
    with st.form(key="chat_form", clear_on_submit=True, border=False):
        col1, col2 = st.columns([0.85, 0.15])
        with col1:
            user_input = st.text_area(
                _voice.QUERY_INPUT_LABEL,
                value=default_input_val,
                placeholder=t("chat_input_placeholder", lang),
                height=68,
                label_visibility="collapsed"
            )
        with col2:
            submit_button = st.form_submit_button(t("send_btn", lang), use_container_width=True)

        if submit_button and user_input and not query_to_run:
            query_to_run = user_input.strip()

    # Consulta por voz (src/voice_input.py): el navegador transcribe y el texto se anade al campo anterior, sin enviarlo.
    components.html(
        _voice.build_voice_widget_html(lang, {k: t(k, lang) for k in _voice.LABEL_KEYS},
                                       st.session_state.get("app_theme", "auto"),
                                       placeholder=t("chat_input_placeholder", lang)),
        height=_voice.WIDGET_HEIGHT, scrolling=False)

# Consulta fallida en la ejecucion anterior: el formulario ya la muestra en el cuadro (prefill_query, leido antes de
# pintar st.form) y aqui, despues del formulario, se repite la pregunta con el aviso. Se consume una sola vez.
_failed_query = st.session_state.pop("failed_query", None)
if _failed_query and not query_to_run:
    with st.chat_message("user", avatar="👤"):
        st.markdown(_cr.plain_text_html(_failed_query), unsafe_allow_html=True)
    st.error(t("query_failed_retry", lang))


if query_to_run:
    # La pregunta queda a la vista mientras se procesa (clear_on_submit vacia el formulario al enviar). Se retira al
    # terminar: la consulta actual la vuelve a pintar desde el historial.
    _pending_query = st.empty()
    with _pending_query.container():
        with st.chat_message("user", avatar="👤"):
            st.markdown(_cr.plain_text_html(query_to_run), unsafe_allow_html=True)
    with st.status(t("status_querying", lang), expanded=True) as status:
        rre_mode = getattr(engine.rre, 'operating_mode', 'HYBRID')
        if rre_mode == "HYBRID":
            status.write(t("status_rre_hybrid", lang))
        else:
            status.write(t("status_rre_degraded", lang, reason=getattr(engine.rre, 'degradation_reason', 'Model unavailable')))

        try:
            res = engine.query(query_to_run, language=lang)
        except Exception as exc:  # cuota, timeout o fallo interno: la pregunta no se pierde
            # Solo el tipo: el mensaje de algunos errores HTTP puede incluir la URL con la clave del proveedor.
            print(f"[ERROR] [UI] engine.query fallo: {type(exc).__name__}")
            status.update(label=t("status_failed", lang), state="error", expanded=False)
            st.session_state.prefill_query = query_to_run
            st.session_state.failed_query = query_to_run
            st.rerun()
        retrieved_kuns = res.get('retrieved_kuns_data', [])
        if res.get("source_sha256_verified", False):
            status.write(t("status_sha_verified", lang))
        else:
            status.write(t("status_sha_unverified", lang))
        status.write(t("status_ada_analyzing", lang, count=len(retrieved_kuns)))
        if is_connected:
            status.write(t("status_llm_synthesizing", lang))
        else:
            status.write(t("status_local_compiling", lang))

        dot_code = "digraph {\n  rankdir=LR;\n  node [shape=box, style=filled, fontname=\"Arial\", fontsize=10];\n"
        retrieved_ids = {k['id_conocimiento'] for k in retrieved_kuns}
        for kun in retrieved_kuns:
            color = "#3B82F6" if kun['tipo'] == 'REG' else "#EF4444" if kun['tipo'] == 'PEN' else "#10B981"
            dot_code += f'  "{kun["id_conocimiento"]}" [fillcolor="{color}", fontcolor="white", label="{kun["id_conocimiento"]}\\n{kun["tipo"]}"];\n'
        for kun in retrieved_kuns:
            node_id = kun['id_conocimiento']
            if node_id in engine.kg.edges:
                for edge in engine.kg.edges[node_id]:
                    dest_id = edge['id_destino']
                    if dest_id in retrieved_ids:
                        dot_code += f'  "{node_id}" -> "{dest_id}" [label="{edge["tipo_relacion"]}", fontsize=8];\n'
        dot_code += "}"

        q_tok_usage = res.get("token_usage") or res.get("llm_meta", {}).get("token_usage", {})
        # Una consulta del usuario = un incremento; las llamadas internas solo suman tokens (ver record_user_query).
        record_user_query(usage_tracker, query_to_run, res)

        st.session_state.history.append({
            "query": query_to_run,
            "answer": res['answer'],
            "structured_answer": res.get('structured_answer'),
            # Solo los pasajes citados en la respuesta final (RagEngine); el grafo sigue usando todos los recuperados.
            "trazabilidad": res.get("traceability_kuns_data", retrieved_kuns),
            "dot_code": dot_code,
            "llm_meta": res.get("llm_meta", {}),
            "response_origin": res.get("response_origin"),
            "status": res.get("status"),
            "token_usage": q_tok_usage,
            "rre_operating_mode": res.get("rre_operating_mode", getattr(engine.rre, "operating_mode", "UNKNOWN")),
            "degradation_reason": res.get("degradation_reason"),
            "source_sha256_verified": res.get("source_sha256_verified", False),
            "auxiliary_context": res.get("auxiliary_context") or [],
            "timestamp": time.strftime("%Y-%m-%d %H:%M:%S"),
            "query_id": len(st.session_state.history) + 1
        })
        st.session_state.active_index = len(st.session_state.history) - 1
        status.update(label=t("status_done", lang), state="complete", expanded=False)
        _render_header()
    _pending_query.empty()

# ---------------------------------------------------------------------------------------------------------------
# Presentacion de una consulta (compartida por "Consulta actual" e "Historial de consultas")
# ---------------------------------------------------------------------------------------------------------------
official_pdf_url = "https://78884ca60822a34fb0e6-082b8fd5551e97bc65e327988b444396.ssl.cf3.rackcdn.com/up/2026/08/IJF_Sport_and_Organisation_Rul-1787430903.pdf"


def _prepare_item_view(item):
    """Estructura, citas, resumen limpio y normas de soporte (tarjetas) de un registro del historial."""
    # 1. PREPARACIÓN DE DATOS (Estructura, Citas y Evidencias)
    struct = item.get("structured_answer")
    citations_list = []
    if struct and isinstance(struct, dict):
        citations_list = struct.get("citations", [])

    clean_summary = ""
    if struct and isinstance(struct, dict) and struct.get("summary"):
        raw_summary = struct["summary"]
        clean_summary = struct.get("clean_summary") or clean_presentation_text(raw_summary)

    # Construir catálogo de evidencias normativas certificadas
    evidence_entries = []
    seen_evidence_keys = set()
    is_source_verified = bool(item.get("source_sha256_verified", False))

    if citations_list:
        for c in citations_list:
            if isinstance(c, dict):
                pid = c.get("passage_id") or c.get("article_id")
                if pid and pid in seen_evidence_keys:
                    continue
                if pid:
                    seen_evidence_keys.add(pid)

                raw_art = str(c.get("article_id") or c.get("title") or "Norma Oficial").strip()
                clean_art = re.sub(r"^(?:art\.?\s*)+article\s*", "Art. ", raw_art, flags=re.IGNORECASE)
                clean_art = re.sub(r"^article\s+", "Art. ", clean_art, flags=re.IGNORECASE)
                art_label = clean_art
                title = c.get("title") or art_label

                raw_page = c.get("page_number") if c.get("page_number") is not None else c.get("page")
                page_num = None
                if raw_page is not None:
                    try:
                        val = int(raw_page)
                        if val > 0:
                            page_num = val
                    except (ValueError, TypeError):
                        page_num = None

                exact_q = (c.get("exact_quote") or "").strip()
                text_snip = (c.get("text_snippet") or "").strip()
                has_exact = bool(exact_q)
                raw_q = (c.get("quote") or "").strip()
                if text_snip:
                    quote_str = text_snip
                    has_exact = True
                elif exact_q:
                    quote_str = exact_q
                    has_exact = True
                elif raw_q:
                    quote_str = raw_q
                    has_exact = False
                else:
                    quote_str = ""
                    has_exact = False

                source_url = c.get("source_url") or official_pdf_url
                is_cit_verified = is_source_verified and bool(c.get("verified", True if is_source_verified else False))

                evidence_entries.append({
                    "passage_id": pid or "",
                    "article_label": art_label,
                    "title": title,
                    "page_number": page_num,
                    "edition": "IJF SOR 2026-08",
                    "verified": is_cit_verified,
                    "quote": quote_str,
                    "has_exact_quote": has_exact,
                    "source_url": source_url,
                    "exact_quote": exact_q
                })

    # EXPERIMENTAL (ADA_EVIDENCE_USED_ONLY): si la respuesta cita sus pasajes, no se completa con los recuperados.
    if len(evidence_entries) < 2 and item.get("trazabilidad") and not (evidence_entries and _ap.evidence_used_enabled()):
        for kun in item["trazabilidad"]:
            kid = kun.get("id_conocimiento")
            if kid and kid in seen_evidence_keys:
                continue
            if kid:
                seen_evidence_keys.add(kid)

            art_num = kun.get("article_id") or kun.get("referencia_especifica", "").split("(")[0].strip()
            raw_art = f"Art. {art_num}" if art_num and not str(art_num).lower().startswith("art") else (art_num or "Norma")
            art_label = re.sub(r"^(?:art\.?\s*)+article\s*", "Art. ", raw_art, flags=re.IGNORECASE)
            art_label = re.sub(r"^article\s+", "Art. ", art_label, flags=re.IGNORECASE)
            title = kun.get("titulo") or "Disposición Oficial"

            raw_page = kun.get("pdf_page_index") if kun.get("pdf_page_index") is not None else kun.get("page")
            page_num = None
            if raw_page is not None:
                try:
                    val = int(raw_page)
                    if val > 0:
                        page_num = val
                except (ValueError, TypeError):
                    page_num = None

            raw_quote = kun.get("contenido_traduccion") or kun.get("contenido_original") or ""
            if len(raw_quote) > 280:
                raw_quote = raw_quote[:277].rsplit(" ", 1)[0] + "..."

            is_kun_verified = is_source_verified and bool(kun.get("verified", True if is_source_verified else False))
            exact_q = (kun.get("exact_quote") or "").strip()
            has_exact = bool(exact_q)
            quote_str = exact_q if has_exact else raw_quote.strip()

            evidence_entries.append({
                "passage_id": kid or "",
                "article_label": art_label,
                "title": title,
                "page_number": page_num,
                "edition": "IJF SOR 2026-08",
                "verified": is_kun_verified,
                "quote": quote_str,
                "has_exact_quote": has_exact,
                "source_url": kun.get("source_url") or official_pdf_url,
                "exact_quote": exact_q
            })

    return struct, citations_list, clean_summary, evidence_entries


def _render_evidence_card(ev_item, btn_key):
    badge_ver = f'<span class="evidence-badge-verified">✓ {t("evidence_verified_badge", lang)}</span>' if ev_item["verified"] else ''
    p_label = t("evidence_page_label", lang)
    badge_page = f'<span class="evidence-badge-page">📄 {p_label} {ev_item["page_number"]}</span>' if ev_item["page_number"] is not None else ''

    quote_html = ''
    if ev_item["quote"]:
        escaped_q = html.escape(ev_item["quote"])
        if ev_item.get("has_exact_quote"):
            q_label = t("evidence_quote_label", lang)
            quote_html = f'<div class="normative-quote-box"><div class="quote-type-label">📌 {q_label}</div>“{escaped_q}”</div>'
        else:
            ctx_label = t("evidence_context_label", lang)
            quote_html = f'<div class="normative-context-box"><div class="quote-type-label">📖 {ctx_label}</div>{escaped_q}</div>'

    st.markdown(f"""
<div class="normative-evidence-card">
    <div class="evidence-card-header">
        <span class="evidence-badge-art">📌 {html.escape(str(ev_item["article_label"]))}</span>
        {badge_page}
        {badge_ver}
    </div>
    <div class="evidence-card-title">{html.escape(str(ev_item["title"]))}</div>
    {quote_html}
</div>
""", unsafe_allow_html=True)

    if ev_item["page_number"] is not None:
        btn_col, _ = st.columns([0.48, 0.52])
        with btn_col:
            btn_label = t("evidence_view_pdf_btn", lang, page=ev_item["page_number"])
            if st.button(f"🔍 {btn_label}", key=btn_key, use_container_width=True):
                _pdf_reset_search(clear_input=True)
                st.session_state.pdf_doc_id = "SOR_2026_08_14"
                st.session_state.pdf_doc_title = ""
                st.session_state.pdf_page = int(ev_item["page_number"])
                if ev_item.get("exact_quote"):
                    st.session_state.pdf_quote = ev_item["exact_quote"]
                st.session_state.pdf_article = str(ev_item["article_label"])
                st.session_state.pdf_visible = True
                st.rerun()



def _citation_context(item, struct):
    """Destinos verificados de las referencias de una respuesta (None si ADA_CITATION_UI=0): citas certificadas de la
    respuesta para el SOR y resolucion del RRM para normas complementarias (enlace solo a documentos concretos)."""
    if not _cr.enabled():
        return None
    cits = struct.get("citations") if isinstance(struct, dict) else None
    comp = []
    for kun in item.get("trazabilidad") or []:
        kid = kun.get("id_conocimiento") if isinstance(kun, dict) else None
        if not kid:
            continue
        try:
            res_rrm = _rrm_manager.resolve_reference(kid, kun)
        except Exception:
            continue
        src = kun.get("fuente_origen")
        name = (RESOURCE_DETAILS.get(src) or {}).get("name") or kun.get("titulo") or kid
        comp.append({"id": kid, "name": name, "url": res_rrm.get("url"), "is_clickable": res_rrm.get("is_clickable", False)})
    traz_targets = [
        {
            "passage_id": kun.get("id_conocimiento"),
            "article_id": kun.get("article_id"),
            "title": kun.get("titulo"),
            "page": kun.get("pdf_page_index") if kun.get("pdf_page_index") is not None else kun.get("page"),
            "exact_quote": kun.get("exact_quote") or "",
            "source_url": kun.get("source_url"),
        }
        for kun in (item.get("trazabilidad") or [])
        if isinstance(kun, dict) and kun.get("id_conocimiento")
    ]
    return {
        "targets": _cr.build_targets(cits or [], traz_targets),
        "complementary": _cr.build_complementary(comp),
        "auxiliary": _cr.build_auxiliary_targets(item.get("auxiliary_context") or [], lang=lang),
    }


def _rich_html(text, ctx):
    """Texto de la respuesta como HTML seguro: con referencias interactivas si hay contexto, o como antes."""
    if ctx is None:
        return sanitize_presentation_html(_cr.strip_aux_marks(clean_presentation_text(text)))
    return _cr.render_rich_text(text, ctx["targets"], ctx["complementary"], lang=lang,
                                auxiliary=ctx.get("auxiliary"))


def _render_detail(text, ctx):
    """Campo de la fundamentacion desplegable (vista no unificada): con referencias interactivas y sin codigos
    tecnicos si hay contexto; si ADA_CITATION_UI=0, como antes (Markdown del texto)."""
    if ctx is None:
        st.markdown(text)
    else:
        st.markdown(_rich_html(text, ctx), unsafe_allow_html=True)


def _render_citation_pills(original_i, citations_list):
    """Pildoras "📍 Art. X · Pág. N" y auxiliares bajo la respuesta: abren el visor PDF interno en la pagina."""
    if not _cr.enabled():
        return
    def _open_in_viewer(pill):
        _pdf_reset_search(clear_input=True)
        st.session_state.pdf_doc_id = pill.get("doc_id") or _cr.PRIMARY_DOC_ID
        st.session_state.pdf_doc_title = pill.get("doc") or ""
        st.session_state.pdf_page = int(pill["page"])
        st.session_state.pdf_quote = pill["quote"]
        st.session_state.pdf_article = pill["label"]
        st.session_state.pdf_visible = True
        st.rerun()

    hist = st.session_state.get("history") or []
    item = hist[original_i] if isinstance(original_i, int) and 0 <= original_i < len(hist) else {}
    struct = item.get("structured_answer") if isinstance(item, dict) else None
    _sub_texts = [str((sa or {}).get("answer") or "") for sa in ((struct or {}).get("sub_answers") or [])
                  if isinstance(sa, dict)]
    _scen_texts = []
    for _sc in ((struct or {}).get("scenarios") or []):
        if isinstance(_sc, dict):
            _scen_texts.append(str(_sc.get("verdict") or ""))
            _scen_texts.extend(str(c) for c in (_sc.get("citations") or []) if c)
    cited_text = "\n".join(
        str(x or "") for x in (
            item.get("answer") if isinstance(item, dict) else "",
            (struct or {}).get("summary", "") if isinstance(struct, dict) else "",
            (struct or {}).get("normative_basis", "") if isinstance(struct, dict) else "",
            (struct or {}).get("extended_analysis", "") if isinstance(struct, dict) else "",
            *_sub_texts,
            *_scen_texts,
        ) if x
    )
    sor_pills = _cr.resolve_citation_pills(
        citations_list,
        trazabilidad=item.get("trazabilidad") if isinstance(item, dict) else None,
        lang=lang,
    )
    aux_pills = _cr.build_auxiliary_pills(
        item.get("auxiliary_context") if isinstance(item, dict) else None,
        lang=lang,
        cited_text=cited_text,
    )
    _cr.render_pills(st, [*sor_pills, *aux_pills], f"ijf_cit_pills_{original_i}",
                     t("citations_title_label", lang), _open_in_viewer)


def _scenario_card_html(sc, cite_ctx):
    """HTML seguro de una tarjeta de escenario CONTRAST/CONDITIONAL (M10d)."""
    cond_html = ""
    if sc.get("condition"):
        cond_lbl = html.escape(_ap.scenario_label("condition", lang))
        cond_html = f'<div class="scenario-condition"><strong>{cond_lbl}:</strong> {html.escape(sc["condition"])}</div>'
    verdict_html = _rich_html(sc.get("verdict") or "", cite_ctx)
    cits_html = ""
    raw_cits = [str(c).strip() for c in (sc.get("citations") or []) if str(c or "").strip()]
    if raw_cits:
        tags = " ".join(c if (c.startswith("[") and c.endswith("]")) else f"[{c}]" for c in raw_cits)
        badges = _rich_html(tags, cite_ctx).strip()
        if badges:
            cits_lbl = html.escape(_ap.scenario_label("cites", lang))
            cits_html = f'<div class="scenario-citations"><strong>{cits_lbl}:</strong> {badges}</div>'
    return (
        f'<div class="scenario-card {sc["css"]}">'
        f'<div class="scenario-header">{sc["icon"]} {html.escape(sc["label"])}</div>'
        f'{cond_html}'
        f'<div>{verdict_html}</div>'
        f'{cits_html}'
        f'</div>'
    )


def _render_scenarios_block(struct, cite_ctx):
    scenarios = _ap.scenarios_view(struct, lang)
    if not scenarios:
        return
    st.markdown(f"##### {html.escape(_ap.scenario_label('title', lang))}")
    for sc in scenarios:
        st.markdown(_scenario_card_html(sc, cite_ctx), unsafe_allow_html=True)


def _render_answer_block(item, struct, clean_summary):
    """Origen de la respuesta, avisos de modo y respuesta visible. Devuelve el resumen limpio mostrado."""
    cite_ctx = _citation_context(item, struct)
    item_llm_meta = item.get("llm_meta", {})
    succ_prov = item_llm_meta.get("successful_provider")
    prim_prov = item_llm_meta.get("primary_provider", "")
    # Origen real de la respuesta (derivado del flujo ejecutado, independiente de su exactitud).
    _origin = item.get("response_origin")
    if _origin:
        _o_tipo, _o_title, _o_desc = _ap.origin_badge(_origin, lang)
        _o_icon = {"LLM": "🤖", "LOCAL": "📚", "MIXTA": "🔀", "ACLARACION": "❓"}.get(_o_tipo, "⛔")
        st.markdown(
            f'<div class="origin-badge origin-{_o_tipo.lower()}"><strong>{_o_icon} '
            f'{html.escape(_o_title)}</strong> · {html.escape(_o_desc)}</div>',
            unsafe_allow_html=True)

    # Aviso de Modo Alternativo Local o Conmutación de Cuota IA (solo si el modelo no estaba disponible:
    # una abstencion sin llamada al modelo, p. ej. fuera de dominio, no es "modo local").
    if not succ_prov and not (_origin and _origin.get("tipo") in ("SIN_RESPUESTA", "ACLARACION")):
        st.markdown(f"""
<div class="local-fallback-banner">
    <div class="local-fallback-header">
        <span>{t('local_fallback_banner_title', lang)}</span>
    </div>
    <div class="local-fallback-desc">
        {t('local_fallback_banner_desc', lang)}
    </div>
</div>
""", unsafe_allow_html=True)
    elif item_llm_meta.get("fallback_triggered"):
        st.caption(f"ℹ️ Cuota de {prim_prov} alcanzada. Respuesta generada automáticamente mediante {succ_prov}.")

    # 2. RESPUESTA DIRECTA (Nivel 1 - Visible por defecto)
    # Respuesta unica (ADA_UNIFIED_ANSWER=1): todo el contenido generado y verificado por el DIG se
    # muestra en un solo bloque; no hay desplegable de "ampliar respuesta" ni segunda generacion.
    unified_view = isinstance(struct, dict) and bool(struct) and _ap.unified_enabled(struct)
    if unified_view and _ap.has_sub_answers(struct):
        # Consulta compuesta (M4): veredicto unificado y desglose por subconsulta; la regla aplicable y la
        # aplicacion al caso van en el desplegable de trazabilidad (_render_compound_trace).
        _visible, _trace = _ap.compound_sections(struct, lang)
        with st.container(border=True):
            st.markdown(f"**{html.escape(_ap.unified_header(struct, lang))}**")
            for _field, _title, _text in _visible:
                if _field != "summary":
                    continue
                st.markdown(_rich_html(_text, cite_ctx), unsafe_allow_html=True)
            st.markdown(f"##### {html.escape(_ap.compound_label('breakdown', lang))}")
            for _sa in _ap.sub_answers_view(struct, lang):
                _sa_body = _rich_html(_sa["answer"], cite_ctx) if _sa["answer"] else ""
                _sa_sep = '<span class="verdict-sep"> — </span>' if _sa_body else ""
                st.markdown(
                    f'<div class="sub-answer {_sa["css"]}"><span class="verdict-tag">{_sa["icon"]} '
                    f'{html.escape(_sa["id"])} · {html.escape(_sa["label"])}</span>{_sa_sep}{_sa_body}</div>',
                    unsafe_allow_html=True)
            _render_scenarios_block(struct, cite_ctx)
            for _field, _title, _text in _visible:
                if _field == "summary":
                    continue
                st.markdown(f"##### {html.escape(_title)}")
                st.markdown(_rich_html(_text, cite_ctx), unsafe_allow_html=True)
    elif unified_view:
        with st.container(border=True):
            st.markdown(f"**{html.escape(_ap.unified_header(struct, lang))}**")
            _rendered_scen = False
            for _field, _title, _text in _ap.unified_sections(struct, lang):
                if _title:
                    st.markdown(f"##### {html.escape(_title)}")
                st.markdown(_rich_html(_text, cite_ctx), unsafe_allow_html=True)
                if _field == "summary" and not _rendered_scen:
                    _render_scenarios_block(struct, cite_ctx)
                    _rendered_scen = True
            if not _rendered_scen:
                _render_scenarios_block(struct, cite_ctx)
    elif clean_summary:
        safe_summary = (_rich_html(struct["summary"], cite_ctx)
                        if cite_ctx is not None and isinstance(struct, dict) and struct.get("summary")
                        else sanitize_presentation_html(clean_summary))
        box_title = t("tier1_box_header", lang)
        safe_title = html.escape(box_title)
        st.markdown(
            f"""<div class="tier1-box">
<div class="tier1-title"><strong>{safe_title}</strong></div>
{safe_summary}
</div>""",
            unsafe_allow_html=True
        )

        if "Control de Rigor Normativo" in str(struct.get("limitations", "")) or "Normative Rigor Control" in str(struct.get("limitations", "")):
            st.warning(t("normative_rigor_warning", lang))

    else:
        # Compatibilidad con entradas planas
        raw_ans = item.get('answer', '')
        clean_ans = clean_presentation_text(raw_ans)
        box_title = t("tier1_box_header", lang)
        safe_title = html.escape(box_title)
        if "\n\n---\n\n" in clean_ans:
            parts = clean_ans.split("\n\n---\n\n", 1)
            safe_part0 = sanitize_presentation_html(parts[0])
            st.markdown(
                f"""<div class="tier1-box">
<div class="tier1-title"><strong>{safe_title}</strong></div>
{safe_part0}
</div>""",
                unsafe_allow_html=True
            )
            clean_summary = safe_part0
        else:
            safe_ans = sanitize_presentation_html(clean_ans)
            st.markdown(
                f"""<div class="tier1-box">
<div class="tier1-title"><strong>{safe_title}</strong></div>
{safe_ans}
</div>""",
                unsafe_allow_html=True
            )
            clean_summary = safe_ans

    return clean_summary


def _item_token_usage(item):
    """Tokens de la consulta informados por el proveedor. Estado: 'real' (hay cifras), 'nd' (hubo llamada al modelo
    pero el proveedor no informo tokens) o 'local' (sin llamada al modelo). Nunca se estiman."""
    meta = item.get("llm_meta") or {}
    u = item.get("token_usage") or meta.get("token_usage") or {}
    p_tok = int(u.get("prompt_tokens", 0) or 0)
    c_tok = int(u.get("completion_tokens", 0) or 0)
    t_tok = int(u.get("total_tokens", 0) or 0)
    if t_tok == 0 and (p_tok > 0 or c_tok > 0):
        t_tok = p_tok + c_tok
    if t_tok > 0:
        state = "real"
    elif meta.get("successful_provider"):
        state = "nd"
    else:
        state = "local"
    return p_tok, c_tok, t_tok, state


def _render_token_pill(p_tok, c_tok, t_tok, tok_state, live_avg):
    if tok_state == "real":
        badge_str = t("usage_response_badge", lang, tokens=f"{t_tok:,}", prompt=f"{p_tok:,}",
                      completion=f"{c_tok:,}", avg=f"{live_avg:,}")
    elif tok_state == "nd":
        badge_str = t("usage_response_badge_nd", lang, avg=f"{live_avg:,}")
    else:
        badge_str = t("usage_response_badge_local", lang, avg=f"{live_avg:,}")
    st.markdown(f'<div class="token-usage-pill">{html.escape(badge_str)}</div>', unsafe_allow_html=True)


def _render_query_item(original_i, item):
    """Consulta actual: pregunta, respuesta, consumo, fundamentacion, normas de soporte, auditoria y observaciones."""
    with st.chat_message("user", avatar="👤"):
        st.markdown(_cr.plain_text_html(item['query']), unsafe_allow_html=True)
    with st.chat_message("assistant", avatar="⚖️"):
        item_llm_meta = item.get("llm_meta", {})
        succ_prov = item_llm_meta.get("successful_provider")
        prim_prov = item_llm_meta.get("primary_provider", "")
        struct, citations_list, clean_summary, evidence_entries = _prepare_item_view(item)
        clean_summary = _render_answer_block(item, struct, clean_summary)
        cite_ctx = _citation_context(item, struct)
        unified_view = isinstance(struct, dict) and bool(struct) and _ap.unified_enabled(struct)
        if unified_view and _ap.has_sub_answers(struct):
            # Consulta compuesta (M4): fundamentacion y pildoras del visor en un desplegable cerrado. Mismas
            # pildoras, misma clave y mismo callback que la vista simple; el texto conserva los distintivos 📄 Pág. N.
            with st.expander(_ap.compound_label("trace", lang), expanded=False):
                for _field, _title, _text in _ap.compound_sections(struct, lang)[1]:
                    st.markdown(f"##### {html.escape(_title)}")
                    st.markdown(_rich_html(_text, cite_ctx), unsafe_allow_html=True)
                _render_citation_pills(original_i, citations_list)
        else:
            _render_citation_pills(original_i, citations_list)
        p_tok, c_tok, t_tok, tok_state = _item_token_usage(item)
        live_avg = usage_tracker.get_metrics()["avg_tokens_per_query"]
        _render_token_pill(p_tok, c_tok, t_tok, tok_state, live_avg)

        # 3. VER FUNDAMENTACIÓN NORMATIVA Y ANÁLISIS COMPLETO (Colapsado por defecto)
        has_details = False
        has_graph = bool(item.get('dot_code') and "->" in item.get('dot_code', ''))
        if unified_view:
            # Sin ampliacion: solo el grafo de relaciones entre los pasajes recuperados (no es texto generado).
            if has_graph:
                with st.expander(t("sec_graph_relations", lang), expanded=False):
                    st.caption(t('graph_caption_relations', lang))
                    st.graphviz_chart(item['dot_code'])
        elif struct and isinstance(struct, dict):
            has_details = bool(
                struct.get("normative_basis") or
                struct.get("conditions_and_exceptions") or
                struct.get("extended_analysis") or
                struct.get("limitations") or
                has_graph
            )
            if has_details:
                with st.expander(t("view_details_expander", lang), expanded=False):
                    if struct.get("extended_analysis"):
                        st.markdown(f"#### {t('sec_extended', lang)}")
                        _render_detail(struct["extended_analysis"], cite_ctx)
                    if struct.get("normative_basis"):
                        st.markdown(f"#### {t('sec_normative_basis', lang)}")
                        _render_detail(struct["normative_basis"], cite_ctx)
                    if struct.get("conditions_and_exceptions"):
                        st.markdown(f"#### {t('sec_conditions', lang)}")
                        _render_detail(struct["conditions_and_exceptions"], cite_ctx)
                    if has_graph:
                        st.markdown(f"#### {t('sec_graph_relations', lang)}")
                        st.caption(t('graph_caption_relations', lang))
                        st.graphviz_chart(item['dot_code'])
                    if struct.get("limitations"):
                        st.markdown(f"#### {t('sec_limitations', lang)}")
                        _render_detail(struct["limitations"], cite_ctx)
        elif "\n\n---\n\n" in item.get('answer', ''):
            parts = item.get('answer', '').split("\n\n---\n\n", 1)
            with st.expander(t("view_details_expander", lang), expanded=False):
                st.markdown(parts[1])
                if has_graph:
                    st.markdown(f"#### {t('sec_graph_relations', lang)}")
                    st.caption(t('graph_caption_relations', lang))
                    st.graphviz_chart(item['dot_code'])
        elif has_graph:
            with st.expander(t("view_details_expander", lang), expanded=False):
                st.markdown(f"#### {t('sec_graph_relations', lang)}")
                st.caption(t('graph_caption_relations', lang))
                st.graphviz_chart(item['dot_code'])

        # 4. EVIDENCIAS NORMATIVAS CERTIFICADAS (Colapsado por defecto)
        if evidence_entries:
            with st.expander(f"⚖️ {t('evidences_section_title', lang)}", expanded=False):
                st.markdown(f"""
<div class="evidence-section-header">
    <span class="evidence-section-title">⚖️ {t('evidences_section_title', lang)}</span>
    <span class="evidence-badge-edition">IJF SOR 2026-08</span>
</div>
<div class="evidence-section-subtitle">{t('evidences_section_subtitle', lang)}</div>
""", unsafe_allow_html=True)
                for ev_idx, ev in enumerate(evidence_entries):
                    _render_evidence_card(ev, f"ev_pdf_{original_i}_{ev_idx}")

        # 5. PANEL DE AUDITORÍA TÉCNICA Y TRAZABILIDAD (Colapsado por defecto)
        is_fallback = "lo siento" in item.get('answer', '').lower() or "sorry" in item.get('answer', '').lower()
        with st.expander(t("expander_audit_metadata", lang), expanded=False):
            audit_mode = item.get("rre_operating_mode", getattr(engine.rre, "operating_mode", "HYBRID"))
            deg_reason = f" ({item.get('degradation_reason')})" if item.get('degradation_reason') else ""
            _audit_tokens = (f"{t_tok:,} (P: {p_tok:,} | R: {c_tok:,}) • Prom: {live_avg:,}" if tok_state == "real"
                             else ("N/D" if tok_state == "nd" else "0") + f" • Prom: {live_avg:,}")
            audit_sha = t("pdf_source_caption", lang) if item.get("source_sha256_verified", False) else t("pdf_source_unverified_caption", lang)

            # Solo lo que realmente se ejecuto: sin llamada de analisis no se atribuye ningun modelo.
            prov_name = item_llm_meta.get("successful_provider") or "—"
            model_name = item_llm_meta.get("successful_model") or ("modelo no utilizado" if lang != "en" else "model not used")

            st.markdown(f"""
<div class="audit-panel-grid">
    <div class="audit-panel-item">
<div class="audit-panel-label">{t('audit_rre_title', lang)}</div>
<div class="audit-panel-value">⚙️ {audit_mode}{deg_reason}</div>
    </div>
    <div class="audit-panel-item">
<div class="audit-panel-label">{t('audit_sha_title', lang)}</div>
<div class="audit-panel-value">🔒 {audit_sha}</div>
    </div>
    <div class="audit-panel-item">
<div class="audit-panel-label">{t('audit_provider_title', lang)}</div>
<div class="audit-panel-value">🤖 {prov_name} ({model_name})</div>
    </div>
    <div class="audit-panel-item">
<div class="audit-panel-label">{t('audit_tokens_title', lang)}</div>
<div class="audit-panel-value">🔢 {_audit_tokens}</div>
    </div>
</div>
""", unsafe_allow_html=True)

            if item_llm_meta.get("fallback_triggered") and succ_prov:
                st.info(t("fallback_badge_notice", lang, primary=prim_prov, secondary=succ_prov))
            elif item_llm_meta.get("fallback_attempted") and not succ_prov:
                st.warning(t("fallback_all_failed_notice", lang))

            tab_cite, tab_graph = st.tabs([t("tab_traceability", lang), t("tab_graph", lang)])

            with tab_cite:
                with st.expander(t("sidebar_sources_title", lang), expanded=False):
                    st.markdown(t("source_availability_notice", lang), unsafe_allow_html=True)

                if not is_fallback and item.get('trazabilidad'):
                    for kun in item['trazabilidad']:
                        res_rrm = _rrm_manager.resolve_reference(kun['id_conocimiento'], kun)
                        url = res_rrm.get("url")
                        is_clickable = res_rrm.get("is_clickable", True)
                        op_status = res_rrm.get("operational_status", "AVAILABLE")

                        source_id = kun['fuente_origen']
                        ref_spec = kun.get('referencia_especifica', 'Rules')
                        name = RESOURCE_DETAILS[source_id]["name"] if source_id in RESOURCE_DETAILS else "Official Source"

                        if is_clickable and url:
                            source_link = f"[{name} ({ref_spec})]({url})"
                        elif op_status == "DELETED":
                            source_link = f"~~{name} ({ref_spec})~~"
                        else:
                            source_link = f"{name} ({ref_spec})"

                        badge_emoji = "🟢"
                        if op_status == "MIGRATED":
                            badge_emoji = "🟡"
                        elif op_status == "FALLBACK_GENERAL":
                            badge_emoji = "🔵"
                        elif op_status == "DELETED":
                            badge_emoji = "🔴"

                        st.markdown(f"**{kun['id_conocimiento']}: {kun['titulo']}** &nbsp; {badge_emoji} *{res_rrm.get('ux_message', '')}*")
                        st.markdown(f"* **{t('source_label', lang)}** {source_link}")
                        st.write(f"* {t('original_text_label', lang)} *\"{kun.get('contenido_original', kun['contenido_traduccion'])}\"*")
                        st.write(f"* {t('interpretation_label', lang)} {kun['interpretacion']}")
                        st.write("---")
                else:
                    st.info(t("no_traceability_msg", lang))

            with tab_graph:
                if item.get('dot_code'):
                    st.graphviz_chart(item['dot_code'])
                else:
                    st.info(t("no_graph_msg", lang))

        # 6. CANAL DE OBSERVACIONES Y FEEDBACK (RESALTADO DESTACADO)
        st.markdown(f"""
<div class="feedback-highlight-banner">
    <div class="feedback-highlight-badge">💬 {t('feedback_expander', lang)}</div>
    <div class="feedback-highlight-text">{t('feedback_caption', lang)}</div>
</div>
""", unsafe_allow_html=True)

        with st.expander(f"{t('feedback_expander', lang)} — Reportar novedad o sugerencia", expanded=False):
            with st.form(key=f"feedback_form_{original_i}", clear_on_submit=True):
                tipo_novedad_sel = st.selectbox(
                    t("feedback_type_label", lang),
                    options=TIPOS_NOVEDAD,
                    key=f"feedback_type_{original_i}"
                )
                comentario_user = st.text_area(
                    t("feedback_comment_label", lang),
                    placeholder=t("feedback_comment_placeholder", lang),
                    height=90,
                    key=f"feedback_comment_{original_i}"
                )
                uploaded_evidence = st.file_uploader(
                    t("feedback_attachment_label", lang),
                    type=["png", "jpg", "jpeg", "pdf"],
                    key=f"feedback_file_{original_i}"
                )
                submit_obs = st.form_submit_button(t("feedback_submit_btn", lang), use_container_width=True)

                if submit_obs:
                    att_bytes = None
                    att_name = None
                    att_mime = None
                    if uploaded_evidence is not None:
                        att_bytes = uploaded_evidence.getvalue()
                        att_name = uploaded_evidence.name
                        att_mime = uploaded_evidence.type

                    res_obs = record_observation(
                        tipo_novedad=tipo_novedad_sel,
                        comentario=comentario_user,
                        query=item.get("query"),
                        response_summary=clean_summary or item.get("answer"),
                        citations=citations_list,
                        edition="2026-08 (Official)" if engine.is_2026_08 else "2026-01 (Historical)",
                        session_id=st.session_state.get("session_id", "session_anonymous"),
                        extra_metadata={
                            "lang": lang,
                            "ui_section": "response_card",
                            "app_version": APP_VERSION
                        },
                        attachment_bytes=att_bytes,
                        attachment_filename=att_name,
                        attachment_mime=att_mime
                    )
                    if res_obs.get("success"):
                        st.success(t("feedback_success", lang, message=res_obs.get('message'), obs_id=res_obs.get('observation_id')))
                    else:
                        st.error(t("feedback_error", lang, message=res_obs.get('message')))



def _render_history_tab():
    """Consultas anteriores de la sesion (todas menos la actual), en orden cronologico inverso. Cada registro es una
    tarjeta independiente con CONSULTA, RESPUESTA y NORMAS DE SOPORTE; no recalcula ni contabiliza nada."""
    hist = st.session_state.history
    cur = st.session_state.active_index
    records = [(i, it) for i, it in enumerate(hist) if i != cur]
    if not records:
        st.info(t("history_empty", lang))
        return
    for i, it in reversed(records):
        p_tok, c_tok, t_tok, tok_state = _item_token_usage(it)
        meta = it.get("llm_meta") or {}
        tok_txt = f"{t_tok:,} tokens" if tok_state == "real" else (
            t("history_tokens_nd", lang) if tok_state == "nd" else "0 tokens")
        meta_txt = " · ".join(x for x in (it.get("timestamp") or "", it.get("status") or "",
                                          meta.get("successful_model") or "", tok_txt) if x)
        with st.container(border=True):
            st.markdown(
                f'<div class="history-card-header"><span class="history-card-title">'
                f'{html.escape(t("history_record_title", lang, n=it.get("query_id") or i + 1))}</span>'
                f'<span class="history-card-meta">{html.escape(meta_txt)}</span></div>'
                f'<div class="history-section-label">{html.escape(t("history_question_label", lang))}</div>'
                f'<div class="history-question">{html.escape(it.get("query") or "")}</div>',
                unsafe_allow_html=True)
            if st.toggle(t("history_show_record", lang), key=f"hist_open_{i}", value=False):
                struct, _cits, clean_summary, evidence_entries = _prepare_item_view(it)
                st.markdown(f'<div class="history-section-label">{html.escape(t("history_answer_label", lang))}</div>',
                            unsafe_allow_html=True)
                _render_answer_block(it, struct, clean_summary)
                st.markdown(f'<div class="history-section-label">{html.escape(t("history_norms_label", lang))}</div>',
                            unsafe_allow_html=True)
                if evidence_entries:
                    for k, ev in enumerate(evidence_entries):
                        _render_evidence_card(ev, f"hist_ev_pdf_{i}_{k}")
                else:
                    st.caption(t("history_no_norms", lang))
            if st.button(t("history_make_current", lang), key=f"hist_make_current_{i}"):
                st.session_state.active_index = i
                st.rerun()


if st.session_state.active_index >= 0:

    st.write("---")

    # Layout Dividido: Chat interactivo (izquierda) + Visor PDF Oficial (derecha)

    # Barra de control de layout (toggle para expandir/ocultar visor)
    col_t1, col_t2 = st.columns([0.7, 0.3])
    with col_t2:
        vis_label = t("btn_hide_pdf", lang) if st.session_state.pdf_visible else t("btn_show_pdf", lang)
        if st.button(vis_label, key="toggle_pdf_btn", use_container_width=True):
            st.session_state.pdf_visible = not st.session_state.pdf_visible
            st.rerun()

    if st.session_state.pdf_visible:
        col_chat, col_viewer = st.columns([0.52, 0.48], gap="medium")
    else:
        col_chat = st.container()
        col_viewer = None

    with col_chat:
        _n_prev = len(st.session_state.history) - 1
        tab_current, tab_history = st.tabs([t("tab_current_query", lang), t("tab_query_history", lang, n=_n_prev)])
        with tab_current:
            _render_query_item(st.session_state.active_index, st.session_state.history[st.session_state.active_index])
        with tab_history:
            _render_history_tab()

    # Panel Derecho: Visor interactivo PDF con PDF.js streaming
    if col_viewer is not None:
        with col_viewer:
            _render_pdf_search_panel()
            active_doc = _active_pdf_doc()
            is_primary_doc = (active_doc.get("doc_id") == _cr.PRIMARY_DOC_ID)
            active_art = st.session_state.pdf_article or (
                active_doc.get("badge") if not is_primary_doc else "SOR 2026"
            )
            active_p = st.session_state.pdf_page
            viewer_title = t("pdf_viewer_title", lang, article=active_art, page=active_p)
            badge_label = t("pdf_edition_badge", lang) if is_primary_doc else html.escape(str(active_doc.get("title") or ""))
            st.markdown(
                f"""<div class="pdf-viewer-header">
                <span>{viewer_title}</span>
                <span style="font-size: 0.78rem; opacity: 0.9;">{badge_label}</span>
                </div>""",
                unsafe_allow_html=True
            )
            active_pdf_path = active_doc.get("path") or LOCAL_PDF_PATH
            viewer_pdf_url = active_doc.get("url") or (official_pdf_url if is_primary_doc else "")
            page_b64_data = get_pdf_page_base64(st.session_state.pdf_page, active_pdf_path)
            render_pdf_viewer(
                pdf_url=viewer_pdf_url,
                initial_page=st.session_state.pdf_page,
                search_quote=st.session_state.get("pdf_search_term") or st.session_state.pdf_quote,
                search_mode="term" if st.session_state.get("pdf_search_term") else "quote",
                zoom_level=st.session_state.pdf_zoom,
                height=840,
                page_b64=page_b64_data,
                lang=lang,
                active_match=st.session_state.get("pdf_active_match", 0),
                total_pages=_pdf_page_count(active_pdf_path)
            )
else:
    render_custom_html(f"""<div style="text-align: center; margin-top: 1.6rem; margin-bottom: 1.2rem;">
    <h1 style="font-family: 'Outfit', sans-serif; color: var(--ijf-title-color); font-size: 2.05rem; font-weight: 700; line-height: 1.05; margin-bottom: 0.4rem; max-width: 28rem; margin-left: auto; margin-right: auto;">{t('welcome_title', lang)}</h1>
    <p style="font-size: 0.88rem; color: var(--ijf-subtitle-color); max-width: 640px; margin: 0 auto; line-height: 1.5; margin-bottom: 1rem; font-weight: 400;">{t('app_subtitle', lang)}</p>
</div>""")

st.write("---")
with st.expander(t("scope_expander_title", lang)):
    st.markdown(t("scope_certified_kuns", lang, count=kg_metrics['nodes_count']))
    col_cov, col_uncov = st.columns(2)
    with col_cov:
        st.markdown(f"{t('scope_covered_title', lang)}\n{t('scope_covered_body', lang)}")
    with col_uncov:
        st.markdown(f"{t('scope_uncovered_title', lang)}\n{t('scope_uncovered_body', lang)}")
