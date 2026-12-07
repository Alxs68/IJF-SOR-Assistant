# CONSTITUCIÓN DE ARQUITECTURA — IJF-SOR-Assistant

## 1. Roles y Gobernanza del Equipo de IA
Para evitar conflictos de estilo, código duplicado y parches superpuestos, cada herramienta tiene un rol estricto:
- **Humano (Product Owner / Experto IJF SOR):** Aprueba cada misión, valida las respuestas frente al reglamento oficial y autoriza commits, merges a `main` y despliegues.
- **Gemini (Arquitecto Jefe):** Define el diseño integral en 4 capas, audita la estructura global y redacta las misiones atómicas.
- **Claude / Claude Code (Constructor Principal):** Ejecuta la refactorización del núcleo Python (`src/rre_engine.py`, `src/ada_assistant.py`, `DataContext`, unificación de validadores) exclusivamente dentro de ramas `refactor/*`.
- **Google Antigravity (Segundo Constructor / Infraestructura y UI):** Ejecuta tareas aisladas en interfaz (`app.py`, `src/i18n/`), despliegue/optimización RAM en Oracle Cloud (`deploy/`, `Dockerfile`, ONNX) y baterías de prueba. Nunca trabaja simultáneamente sobre los mismos archivos que Claude.
- **ChatGPT (Auditor QA):** Diseña casos de prueba del reglamento (`tests/golden_questions.json` `[OBJETIVO DE REFACTORIZACIÓN]`) y audita los `git diff` antes de pasar a producción.

## 2. Entorno, Seguridad y Restricciones Operativas
- **Producción:** VM ARM en Oracle Cloud (Ubuntu 24.04) con límite estricto de ~2.5 GB de RAM.
- **Rama protegida:** `main` es producción. **PROHIBIDO** modificarla directamente; trabajar siempre en ramas `refactor/*` o `fix/*`.
- **Control de Git y Producción:** Sin `commit`, `push` ni `stash` sin autorización expresa del Humano. No tocar producción ni DNS; acceso SSH a OCI solo con aprobación previa.
- **Archivos e Invariantes Intocables:**
  - Nunca borrar ni sobrescribir `data/feedback/` ni `docker-compose.override.yml`.
  - No abrir `test_sealed` ni modificar corpus oficial, `SHADOW` o benchmarks sin orden explícita.
  - No ejecutar llamadas reales a APIs de Gemini ni Groq sin autorización (usar mocks/fixtures en `tests/`).
  - No alterar las reglas `DIG-05` ni `DIG-09` de integridad normativa.

## 3. Arquitectura Oficial en 4 Capas (Única Fuente de Verdad)
Todo el código activo debe pertenecer exclusivamente a una de estas 4 capas. Los componentes marcados `[OBJETIVO DE REFACTORIZACIÓN]` todavía no existen. Salvo indicación, los módulos están en `src/`:
1. **Datos y Corpus (`config/`, `data/`):** Una única edición oficial del SOR y un único cargador compartido en memoria (`DataContext`, en `src/data_context.py`). Prohibido cargar `passages_candidate.json` o el grafo múltiples veces.
   - Módulos activos: `data_context.py`, `corpus_config.py`, `corpus_manifest.py` (manifiesto multifuente `config/corpus_manifest.json`, SHA-256 verificado al iniciar), `document_governance.py`, `document_validator.py`, `reference_manager.py`.
   - Capa derivada Padre-Hijo (M9a): `data/derived/parent_child_v1/`, generada con `scripts/build_parent_child_index.py` y auditada con `scripts/audit_chunks.py`. La consume el RRE a través de `parent_child_retriever.py` (M9b).
2. **Recuperación Híbrida:** Búsqueda híbrida (léxica + vectorial + grafo).
   - Módulos activos: `query_decomposition.py` (descomposición previa en subconsultas), `rre_engine.py`, `graph_manager.py`, `domain_lexicon.py`, `normative_ontology.py`, `multisource_retriever.py`, `normative_semantic_ranker.py`, `scope_preference.py`, `passage_stitcher.py`, `evidence_reassembly.py`, `ood_detector.py`, `negative_domain_anchor_scoring.py`, `referee_command_disambiguator.py`, `parent_child_retriever.py` (canal Padre-Hijo, M9b: `RRE_PARENT_CHILD=1` por defecto; los padres SOR puntúan pasajes del corpus y los de nivel 2-3 viajan como contexto auxiliar).
   - Heredado, pendiente de retirada: `vector_store.py` (lo importa `rag_engine.py`).
3. **Síntesis e Integridad:** Generación de respuesta, verificación determinista y trazabilidad documental.
   - Módulos activos: `rag_engine.py`, `ada_assistant.py`, `llm_provider.py`, `decision_integrity.py`, `dig_number_normalization.py`, `answer_verification.py`, `normative_validator.py`, `evidence_attribution.py`, `reference_integrity.py`, `response_structurer.py`, `citation_resolver.py`, `citation_render.py`, `usage_tracker.py`, `semantic_cache.py` (M11d: reutiliza respuestas certificadas con `ADA_SEMANTIC_CACHE=1`).
   - Enrutador LLM en 3 niveles (`llm_provider.py`), único punto de acceso a los proveedores: `gemini_free` (`GEMINI_API_KEY` o `GEMINI_API_KEY_FREE`) → `groq_free` (`GROQ_API_KEY`, `GROQ_MODEL`; se salta sin llamar si el payload estimado supera `GROQ_MAX_INPUT_TOKENS`) → `gemini_paid` (`GEMINI_API_KEY_PAID`, opcional; contexto compactado a `PAID_FALLBACK_MAX_PASSAGES`) → `local_fallback`. El modelo Gemini depende de la tarea (M1 descomposición, M3 síntesis, V4 verificación) y se configura por entorno, nunca en el código del flujo. El nivel que atiende cada llamada queda en `llm_meta` y en `usage_metrics.json`.
4. **Presentación (`app.py`, `src/i18n/`):** Interfaz Streamlit ligera. Prohibido meter lógica de negocio o reglas RAG dentro de `app.py`.
   - Módulos activos: `answer_presentation.py`, `voice_input.py`, `feedback_manager.py`, `app_version.py`.

## 4. Prohibiciones Estrictas (Cero Deuda Técnica)
- **PROHIBIDO** crear scripts sueltos (`patch_*.py`, `fix_*.py`, `apply_*.py`, `debug_*.py`, `test_*.py` fuera de `tests/`) en la raíz o en `scratch/`.
  - **Excepción transitoria:** `scratch/fix_graph_reciprocity.py` permanece en su ruta hasta su migración a `scripts/utils/`, porque lo importan `scripts/recompile_all.py`, `scripts/complete_appendix_d.py` y `scripts/complete_sor_extraction.py`.
- **PROHIBIDO** duplicar diccionarios de sinónimos o glosarios ES/EN; todo va centralizado en `src/domain_lexicon.py`.
- **PROHIBIDO** añadir reglas hardcoded (`if passage_id == ...` o boosts por página fija) en `rre_engine.py`.
- **PROHIBIDO** dejar código muerto o rutas de versiones antiguas del corpus inalcanzables.
- **PROHIBIDO** mover o eliminar un archivo sin verificar previamente sus importaciones en `src/`, `tests/`, `scripts/`, `experiments/` y `deploy/`.

## 5. Protocolo Obligatorio por Misión
Antes de modificar archivos:
1. Confirmar que la rama activa NO es `main`.
2. Declarar qué archivos se van a modificar (máximo **3 archivos de código fuente**, `src/` o `app.py`, por misión; no cuentan la documentación ni los tests) y verificar referencias cruzadas antes de mover/borrar cualquier módulo.
3. Ejecutar `pytest tests` al finalizar, presentar el resumen limpio de cambios y esperar autorización antes de hacer `commit`.
