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
- [ ] **Re-verificación final K1 y K5 con Gemini.** Requisito para el merge a `main`. El 402 está resuelto (clave nueva). Ahora la bloquea la latencia de `gemini-flash-latest`: supera los 35 s en el verificador y el análisis.
- [ ] **M6 (propuesta).** Recuperación de la regla de shido por salir del área de combate (K2 Q1, falla en A y en B).
- [ ] **Deuda pendiente.** Tabla fija de figuras `f1.3.x` → pasajes `P038` en `rre_engine.py` (~l.1570). Lista de palabras clave en español para detectar el idioma en `_translate_to_technical_english`.
