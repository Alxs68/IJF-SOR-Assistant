# CONSTITUCIÓN DE ARQUITECTURA — IJF-SOR-Assistant

## 1. Roles y Gobernanza del Equipo de IA
Para evitar conflictos de estilo, código duplicado y parches superpuestos, cada herramienta tiene un rol estricto:
- **Humano (Product Owner / Experto IJF SOR):** Aprueba cada misión, valida las respuestas frente al reglamento oficial y autoriza commits, merges a `main` y despliegues.
- **Gemini (Arquitecto Jefe):** Define el diseño integral en 4 capas, audita la estructura global y redacta las misiones atómicas.
- **Claude / Claude Code (Constructor Principal):** Ejecuta la refactorización del núcleo Python (`src/rre_engine.py`, `src/ada_assistant.py`, `DataContext`, unificación de validadores) exclusivamente dentro de ramas `refactor/*`.
- **Google Antigravity (Segundo Constructor / Infraestructura y UI):** Ejecuta tareas aisladas en interfaz (`app.py`, `src/i18n/`), despliegue/optimización RAM en Oracle Cloud (`deploy/`, `Dockerfile`, ONNX) y baterías de prueba. Nunca trabaja simultáneamente sobre los mismos archivos que Claude.
- **ChatGPT (Auditor QA):** Diseña casos de prueba del reglamento (`tests/golden_questions.json`) y audita los `git diff` antes de pasar a producción.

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
Todo el código activo debe pertenecer exclusivamente a una de estas 4 capas:
1. **Datos y Corpus (`config/`, `data/`):** Una única edición oficial del SOR y un único cargador compartido en memoria (`DataContext`). Prohibido cargar `passages_candidate.json` o el grafo múltiples veces.
2. **Recuperación Híbrida (`src/rre_engine.py`, `src/graph_manager.py`, `src/domain_lexicon.py`):** Búsqueda híbrida (léxica + vectorial + grafo).
3. **Síntesis e Integridad (`src/ada_assistant.py`, `src/decision_integrity.py`, `src/citation_render.py`):** Generación de respuesta, verificación determinista y trazabilidad documental.
4. **Presentación (`app.py`, `src/i18n/`):** Interfaz Streamlit ligera. Prohibido meter lógica de negocio o reglas RAG dentro de `app.py`.

## 4. Prohibiciones Estrictas (Cero Deuda Técnica)
- **PROHIBIDO** crear scripts sueltos (`patch_*.py`, `fix_*.py`, `apply_*.py`, `debug_*.py`, `test_*.py` fuera de `tests/`) en la raíz o en `scratch/`.
- **PROHIBIDO** duplicar diccionarios de sinónimos o glosarios ES/EN; todo va centralizado en un único módulo léxico.
- **PROHIBIDO** añadir reglas hardcoded (`if passage_id == ...` o boosts por página fija) en `rre_engine.py`.
- **PROHIBIDO** dejar código muerto o rutas de versiones antiguas del corpus inalcanzables.
- **PROHIBIDO** mover o eliminar un archivo sin verificar previamente sus importaciones en `src/`, `tests/`, `scripts/`, `experiments/` y `deploy/`.

## 5. Protocolo Obligatorio por Misión
Antes de modificar archivos:
1. Confirmar que la rama activa NO es `main`.
2. Declarar qué archivos se van a modificar (máximo 3 por misión) y verificar referencias cruzadas antes de mover/borrar cualquier módulo.
3. Ejecutar `pytest tests` al finalizar, presentar el resumen limpio de cambios y esperar autorización antes de hacer `commit`.
