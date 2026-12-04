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
- [ ] **M0. Limpieza de hardcodeo.** Quitar las equivalencias fijas del prompt de traducción, el diccionario local de la traducción y la regla P168/P169 de `rre_engine.py`. Medir R@5 en DEV y una A/B solo con Gemini (autorización aparte).
