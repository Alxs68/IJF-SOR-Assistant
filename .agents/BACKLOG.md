# Backlog: refactor del flujo consulta → respuesta

Orden aprobado por el Product Owner (2026-12-04): M1 → M2 → M3 → M4 → M0.

- [x] **M1. Descomposición de la consulta.** `src/query_decomposition.py`, `src/llm_provider.py`, `src/ada_assistant.py`. Rama `refactor/m1-descomposicion-consultas`, commit `c0c8ae3`.
- [x] **M2. Recuperación paralela y presupuesto.** `src/rre_engine.py`, `src/ada_assistant.py`. Rama `refactor/m2-recuperacion-paralela`. R@5 DEV 0.806; pytest 1107 pasan, 0 fallan:
  - 2–3 hilos;
  - `B_MAX=10`, `K_MIN=2`, tope de 12 pasajes;
  - deduplicación por ID, luego similitud ≥ 85 %, luego artículo y página;
  - reparto por turnos y `matched_sub_ids`.
- [x] **M3. Síntesis y verificación por subconsulta.** `src/ada_assistant.py`, `src/llm_provider.py`, `src/answer_verification.py`. Rama `refactor/m3-sintesis-verificacion`; pytest 1122 pasan, 0 fallan:
  - campo `sub_answers` con veredicto SI/NO/CONDICIONAL/SIN_RESPALDO;
  - una subconsulta sin respaldo se marca `SIN_RESPALDO` y las demás se responden; nunca se abstiene la consulta entera.
- [x] **M4. Presentación.** `app.py`, `src/answer_presentation.py`, `src/citation_render.py`. Rama `refactor/m4-presentacion-colapsada`:
  - veredicto y `sub_answers` visibles;
  - trazabilidad en un `st.expander` cerrado;
  - píldoras y `📄 Pág. N` intactos;
  - "Article X" → "Artículo X" en español.
- [x] **M0. Limpieza de hardcodeo y A/B con Gemini.** `src/rre_engine.py`, `src/ada_assistant.py`, `src/normative_ontology.py`. Rama `refactor/m0-limpieza-ab`. R@5 DEV 0.806. A/B en `.agents/ab_report_m0.md`.
- [x] **M5.** Coherencia entre el resumen y `sub_answers` en V4 (caso K2), en `src/answer_verification.py`. Además, `sitting`/`seated` → «buttock landing» (yuko, Art. 15), en `src/domain_lexicon.py`.
- [x] **Re-verificación K1 y K2 con Gemini.** K1 Q4 = yuko (CONDICIONAL, cita P168); K2 PARCIAL (Q2 SI, sin necesitar M5).
- [ ] **M7 (propuesta).** Falso positivo de la capa 1c de V4: los números de enumeración («4)», «Estado 4») se toman por cifras sin respaldo.
- [x] **M8.** Dimensiones de decisión (control del combate y gradación) en la descomposición, y nodo correlativo por remisión del grafo. Recuperación de K5 y K1 confirmada en vivo.
- [x] **Modelos vigentes y espera ante 503.** `src/llm_provider.py`, `src/ada_assistant.py`.
- [x] **Enrutador de proveedores en 3 niveles.** `src/llm_provider.py`, `src/ada_assistant.py`, `src/usage_tracker.py`; solo mocks.
- [x] **Re-verificación final K1 y K5 con Gemini (2026-12-05).** Ambas dan SUCCESS. Se resolvió con `LLM_MAX_OUTPUT_TOKENS=8192` y `LLM_TIMEOUT_GEMINI_SECS=60` en `docker-compose.yml`.
- [~] **M6 (2026-12-05, parcial).** Equivalencias de salida del área en `domain_lexicon.py`. Solo «empujado» (ES) y «to avoid an attack» recuperan el Art. 18.1.1-5 (P177). **K2** (global y por subconsultas), «pushed out», «forces the opponent outside» y «both step out … grip fight» siguen fallando. El canal denso no sitúa el pasaje largo del Art. 18.1.1, y la palanca léxica que lo arreglaba (penalty → shido) la prohíbe el invariante de `tests/test_audit_critical_cases.py`: la expansión no puede adelantar la sanción. Hace falta una solución en el RRE, como la recuperación por unidades de artículo. Tests `xfail` en `tests/test_area_exit_retrieval.py`.
- [ ] **M9, después del merge: segmentación granular de artículos con listas largas (Art. 18.1.x).** Que cada punto de una lista de infracciones (por ejemplo, Art. 18.1.1-5: salir intencionadamente del área) sea su propia unidad recuperable, generada estructuralmente al construir `article_units_v2`, sin reglas por pasaje. Cierra M6: K2 Q1, «pushed out», «forces the opponent outside» y «both step out … grip fight» (`xfail` en `tests/test_area_exit_retrieval.py`).
  - Diagnóstico del 2026-12-05: `RRE_UNIT_RETRIEVAL=1` no lo resuelve, porque el Art. 18.1.1 es una sola unidad de 2.122 caracteres. Sube R@5 DEV a 0.823, pero rompe 5 tests (judogi y multievento). Queda apagado.
  - El Product Owner la pidió como «M7»; se registra como M9 porque M7 ya es el falso positivo de la capa 1c.
- [x] **M9a (2026-12-07).** Manifiesto multifuente `config/corpus_manifest.json` (8 PDF, SHA-256 verificado al iniciar en `DataContext`; nivel 1 SOR, 2 guía explicativa, 3 complementarios) e ingesta estructural Padre-Hijo en `data/derived/parent_child_v1/` (747 padres, 2313 hijos, BM25 y FAISS). `scripts/audit_chunks.py`: 100 % de páginas útiles, 0 huérfanos, 0 truncados. El Art. 18.1.1-5 ya es un hijo propio (BM25 lo pone primero para «intentionally go outside the contest area»).
- [x] **M9b (2026-12-07).** Canal Padre-Hijo en el RRE (`src/parent_child_retriever.py`, `RRE_PARENT_CHILD=1` por defecto, peso 0.15 calibrado): hijos BM25 + denso (numpy, equivalente a `children.faiss`) → padre completo → remisiones (`cross_references`, máximo por remitente y sin superarlo). Los padres SOR puntúan sus pasajes del corpus; cada evidencia lleva `parent_chunk_ids` y `parent_child.parents` trae el texto completo del padre. Las remisiones se anexan a la evidencia multievento si sobra cupo. Las consultas con 5+ subconsultas usan 2 saltos y hasta 5 contextos de nivel 2-3 (guía) en `parent_child.auxiliary`. `ADA_DECOMP_MAX_SUBQUERIES` pasa a 7 por defecto. R@5 DEV 0.758 → 0.790 (+2, 0 perdidas).
  - Sigue abierto: los `xfail` de M6 (K2, «pushed out», «forces», «grip fight») no se cierran solo con el canal; ADA aún no lee `parent_child` (M9c).
  - No se añadieron anclas fijas del Art. 9 ni del Art. 12: lo prohíbe CLAUDE.md §4 y, en el SOR 2026-08, el Art. 9 es «Start of the Contest» y el Art. 12 «Sono-mama».
- [ ] **M9c.** ADA distingue `authority_level` 1/2/3 de forma genérica. Incluye la limpieza de restos de puntuación (`,,.`) en `answer_verification.py` (autorizada por el Product Owner). Requiere autorización.
- [ ] **M9d (Antigravity).** Píldoras por documento en `app.py` con `badge` del manifiesto e indicador `has_diagram` de la página citada.
- [x] **H5 (2026-12-05).** Limpieza de conectores colgantes tras la poda y coherencia del resumen con los veredictos NO/SIN_RESPALDO (`answer_verification.py`).
- [ ] **Deuda pendiente.** Tabla fija de figuras `f1.3.x` → pasajes `P038` en `rre_engine.py` (~l.1570). Lista de palabras clave en español para detectar el idioma en `_translate_to_technical_english`.
