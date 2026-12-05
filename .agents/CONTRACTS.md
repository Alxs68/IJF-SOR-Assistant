# Contratos del trabajo desatendido (IJF-SOR-Assistant)

Complementa `CLAUDE.md` (constitución) y `docs/audits/TRASPASO_CLAUDE_CODE_2026-11-17.md`. Si hay conflicto, mandan ellos.

## 1. Módulos intocables (el refactor RAG no los modifica)

| Módulo | Archivos / puntos de contacto | Qué no debe romperse |
|---|---|---|
| Dictado por voz | `src/voice_input.py`; sección de voz de `app.py` (`_voice`) | Transcripción en el navegador y texto añadido al campo sin enviarlo |
| Visor PDF del SOR | `render_pdf_viewer` y `_render_citation_pills` en `app.py`; `src/citation_render.py` | Formato de píldora `{passage_id, label, page, text, help, quote, doc, url}`; claves `st.session_state.pdf_page`, `pdf_quote`, `pdf_article`, `pdf_visible`; distintivo `📄 Pág. N` de `render_rich_text` |
| PWA | `scripts/pwa_server.py`, `pwa/`, `src/pwa_support.py`, `Dockerfile` | `manifest.json`, `service-worker.js`, iconos y botón de instalación |
| Menú lateral | bloque `with st.sidebar` de `app.py`; textos `sidebar_*` de `src/i18n/` | Todas las opciones actuales |

## 2. Cero hardcodeo

- Sin casos, temas, artículos, páginas ni identificadores de pasaje (`SOR-…-P…-S…`) escritos a mano en prompts ni en código.
- El único sitio para sinónimos o glosarios ES/EN es `src/domain_lexicon.py`.
- Sin reglas `if passage_id == …` ni impulsos por página fija en `src/rre_engine.py`.
- Sin modelos ni claves de proveedor fijados en el flujo (`ada_assistant.py`, `query_decomposition.py`): el modelo sale de la tarea (`task_model` en `src/llm_provider.py`, configurable por entorno) y las claves solo de `.env`.

## 2b. Enrutador de proveedores en 3 niveles (`src/llm_provider.py`)

| Nivel | Clave | Modelo | Entra cuando |
|---|---|---|---|
| `gemini_free` | `GEMINI_API_KEY` o `GEMINI_API_KEY_FREE` | de la tarea: M1 `gemini-flash-lite-latest`; M3 y V4 `gemini-flash-latest` | siempre primero (con `LLM_PROVIDER=Gemini`) |
| `groq_free` | `GROQ_API_KEY` | `GROQ_MODEL` | el nivel 1 falla (429, 402, 5xx tras una espera corta por 503, tiempo agotado, sin clave) y el payload estimado cabe en `GROQ_MAX_INPUT_TOKENS` (6500); si no cabe, se salta sin llamar |
| `gemini_paid` | `GEMINI_API_KEY_PAID` (opcional) | el de la tarea | fallan o se saltan los anteriores; el análisis llega compactado a `PAID_FALLBACK_MAX_PASSAGES` (8) pasajes |
| `local_fallback` | — | determinista | ningún nivel responde (o no hay clave de pago): abstención local, sin romper nada |

- Política `manual`: solo el nivel primario.
- Trazabilidad: `llm_meta.tier`, `llm_meta.tier_trace` y `calls[].tier`; en `usage_metrics.json`, `queries_by_tier` y `tier` por consulta.
- Las pruebas nunca llaman a los proveedores: `tests/conftest.py` vacía todas las claves (incluidas `GEMINI_API_KEY_FREE` y `GEMINI_API_KEY_PAID`) y bloquea los hosts.

## 3. Flujo de ramas

- `main` es producción: nunca se modifica directamente.
- Cada misión va en su rama `refactor/*`, que parte de la rama de la misión anterior.
- Máximo 3 archivos de código fuente (`src/` o `app.py`) por misión.
- Cambios nuevos detrás de un interruptor desactivado por defecto (`ADA_QUERY_DECOMPOSITION` para M1–M3).
- Sin push, merge a `main`, despliegue, SSH ni llamadas reales a Gemini o Groq sin autorización expresa.

## 4. Umbrales de aceptación

- `pytest tests -k "not test_voice_field_lookup"`: 0 fallos. `test_voice_field_lookup` falla por el entorno del navegador local y está excluido de la línea base.
- Recuperación: **R@5 ≥ 0.806 en DEV** (benchmark_v2, 62 consultas DICT/LLM, sin LLM). **Nunca abrir `test_sealed`.**
- DIG‑05 y DIG‑09 no se tocan ni se relajan.
