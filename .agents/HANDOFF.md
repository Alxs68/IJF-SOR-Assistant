# Bitácora de traspaso

## 2026-12-04: inicio

- **M1 cerrada** en `refactor/m1-descomposicion-consultas` (commit `c0c8ae3`):
  - una sola llamada al modelo económico, con esquema propio, sustituye a la traducción y devuelve las subconsultas atómicas en español y en inglés técnico;
  - la validación admite magnitudes técnicas y rechaza los localizadores inventados;
  - hay un respaldo estructural por interrogantes;
  - interruptor `ADA_QUERY_DECOMPOSITION=1`, desactivado por defecto;
  - pytest sin `test_voice_field_lookup`: 1081 pasan, 0 fallan.
- **Rama activa:** `refactor/m2-recuperacion-paralela`, creada desde M1.
- **Siguiente paso:** M2, recuperación paralela, presupuesto dinámico y deduplicación en cascada.

## 2026-12-04: M2 cerrada

- **Rama:** `refactor/m2-recuperacion-paralela`, creada desde M1. Interruptor `ADA_QUERY_DECOMPOSITION=1`; sin él, el flujo es el anterior.
- **`src/rre_engine.py`:**
  - `multi_event_budget(n)`: `k = max(2, ceil(10/n))`, `total = min(12, max(10, 2n))`;
  - `retrieve_multi_event(..., balanced_budget=True, sub_ids=...)`: la consulta global se busca primero y sola; después, las subconsultas en paralelo (`RRE_MULTI_EVENT_WORKERS`, 1..3, 3 por defecto);
  - la selección es por turnos con deduplicación en cascada: ID, similitud ≥ 0.85, par artículo y página;
  - cada pasaje lleva `matched_sub_ids`, que incluye las subconsultas cubiertas por un duplicado;
  - los relacionados no repiten ningún pasaje seleccionado;
  - en `multi_event`: `budget`, `coverage`, `uncovered_sub_ids`, `dedup_dropped` y `subquery_errors`.
- **`src/ada_assistant.py`:** en la ruta de la descomposición, el paquete se entrega tal cual al generador y al verificador:
  - sin `_preserve_clause_evidence` ni `_budget_multi_event_evidence`, para no dejar ninguna subconsulta sin pasaje;
  - relacionados solo hasta el tope de 12.
- **Tests nuevos:** `tests/test_multi_event_budget.py` (26). pytest sin `test_voice_field_lookup`: 1107 pasan, 0 fallan.
- **R@5 en DEV** (solo `dev.jsonl`, sin abrir `test_sealed`; interruptores RRE de `docker-compose.yml`): **0.806**. Resultado en `data/eval/m2_recuperacion_2026_12_04/resultados.json`.
  - Ninguna consulta DEV tiene 2 o más interrogantes, así que la ruta M2 no cambia ningún paquete DEV; la descomposición por LLM no se puede medir sin Gemini.
  - Sin `RRE_CHANNEL_CHAMPIONS=1` sale 0.758, igual que antes de M2.
- **Pendiente:**
  - el re-ensamblado (`extra_related`) puede añadir pasajes que pidió el DIG por encima del tope de 12;
  - si `RRE_ENABLE_SHADOW_MODE_MULTISOURCE` se activa, su inicialización diferida es la única no protegida frente a hilos, porque la consulta global se ejecuta antes.
- **Siguiente paso:** M3, síntesis con `sub_answers` y verificador por subconsulta (`SIN_RESPALDO`).

## 2026-12-04: M3 cerrada

- **Rama:** `refactor/m3-sintesis-verificacion`, creada desde M2.
- **Cuándo se activa:** con `ADA_QUERY_DECOMPOSITION=1`, una descomposición compuesta, ruta M2, `ADA_UNIFIED_ANSWER=1` y `ADA_VERIFICATION_V4=1`. Sin V4 el prompt no cambia: no se piden `sub_answers` que nadie verificaría.
- **`src/llm_provider.py`:** `ANALYSIS_SUB_ANSWERS_SCHEMA`, el esquema del análisis con `sub_answers` obligatorio (`id`, `verdict` SI/NO/CONDICIONAL/SIN_RESPALDO, `answer`), situado antes de `summary`. El esquema anterior no cambia.
- **`src/ada_assistant.py`:**
  - el prompt lleva el bloque «SUBCONSULTAS OBLIGATORIAS (ids: …)» y las reglas de `sub_answers`;
  - `summary` pasa a ser el veredicto unificado (1–3 frases, sin desarrollar los artículos);
  - `contract_problems(text, expected_sub_ids)` exige el 100 % de las subconsultas, y si falta alguna se reintenta una vez con el esquema nuevo;
  - las citas se validan por subconsulta en V4, así que una cita inválida no abstiene las demás;
  - `structured_answer` lleva `sub_answers` y `response_kind`, y el resultado lleva `subquery_coverage`, **solo si V4 los verificó**.
- **`src/answer_verification.py`:**
  - cada `sub_answers[i]` pasa por las capas 1b, 1c y 2 contra la unión deduplicada de pasajes;
  - si queda sin frases o sin cita pertinente, o fue omitida, pasa a `SIN_RESPALDO` con un texto estándar;
  - un resumen vaciado se recompone con las respuestas verificadas;
  - `response_kind` = COMPLETA/PARCIAL/NO_CUBIERTA y `answerability` = RESPALDADA;
  - se registra `subquery_coverage` (veredicto, estado, motivo, pasajes citados y frases retiradas).
- **Cuándo se sigue absteniendo toda la consulta:** JSON inválido, DIG‑04 o DIG‑08, y el modo REDUCIDA (sin verificador LLM decide el DIG completo). DIG‑05 y DIG‑09 sin tocar.
- **Tests nuevos:** `tests/test_sub_answers_verification.py` (15). pytest sin `test_voice_field_lookup`: 1122 pasan, 0 fallan.
- **Sin medir con modelo real:** si Gemini rellena bien `sub_answers` y si el verificador real poda en exceso. Hace falta una A/B solo con Gemini, con autorización aparte.
- **Siguiente paso:** M4, presentación (veredicto y `sub_answers` a la vista, trazabilidad plegada, visor intacto).

## 2026-12-04: M4 cerrada

- **Rama:** `refactor/m4-presentacion-colapsada`, creada desde M3.
- **Cuándo se activa:** solo si la respuesta unificada trae `sub_answers` verificados por V4 (ruta M3). Con `ADA_QUERY_DECOMPOSITION=0`, una consulta no compuesta o sin V4, la presentación es la de antes.
- **`src/answer_presentation.py`:**
  - `sub_answers_view(struct, lang)`: id, veredicto, icono (✅ Sí, ⛔ No, ⚠️ Condicional, ❔ Sin respaldo documental), clase CSS y texto;
  - `has_sub_answers(struct)`;
  - `compound_sections(struct, lang)`: veredicto, condiciones y límites a la vista; regla aplicable y aplicación al caso a la trazabilidad;
  - `compound_label` (es/en).
- **`app.py`:**
  - `_render_answer_block`: veredicto unificado, «Desglose por subconsulta» con una tarjeta por subconsulta y condiciones y límites, todo con `_rich_html`, así que los distintivos `📄 Pág. N` se conservan;
  - `_render_query_item`: desplegable cerrado «⚖️ Ver trazabilidad normativa y artículos aplicados (SOR)» con la regla, la aplicación al caso y las píldoras del visor (misma clave `ijf_cit_pills_{i}` y mismo callback `pdf_page`/`pdf_quote`/`pdf_article`/`pdf_visible`);
  - en la vista simple, las píldoras siguen bajo la respuesta;
  - CSS `.sub-answer` con un color por veredicto.
- **`src/citation_render.py`:** `display_mention`: en español, "Article 6.5" se muestra como "Artículo 6.5". Solo cambia el texto visible; la verificación, el enlace y las píldoras no cambian.
- **Sin cambios:** dictado por voz, PWA, barra lateral, visor PDF.
- **Tests nuevos:** `tests/test_m4_presentation.py` (10), entre ellos un AppTest de las píldoras dentro del desplegable y la comprobación de que el diff no toca voz, PWA ni barra lateral.
- **Sin comprobar:** la vista en un navegador con una respuesta real de Gemini.
- **Siguiente paso:** M0, limpieza del hardcodeo, R@5 en DEV y A/B solo con Gemini (autorización aparte).

## 2026-12-04: M0 cerrada

- **Rama:** `refactor/m0-limpieza-ab`, creada desde M4.
- **`src/rre_engine.py`:** la regla de caída lateral ya no apunta a `P168-S188`/`P169-S188`. Usa el ancla estructural F5 `lateral_landing_score` (`normative_ontology.TOPIC_ANCHORS`: `Article 15` con «side» y «degree» en el texto), mediante `_boost_anchor(..., 0.12, inject=0.0)`. Resuelve a los mismos 2 pasajes, así que el comportamiento no cambia. Retirarla sin más hacía fallar TC04 (Art. 14 en lugar del Art. 15).
- **`src/ada_assistant.py`:**
  - el prompt de traducción ya no lleva la lista de equivalencias por tema ni la lista de términos japoneses de ejemplo; quedan dos reglas genéricas (conservar los términos japoneses y usar vocabulario normativo);
  - la proyección local sin modelo usa solo `domain_lexicon.SPANISH_TO_ENGLISH_SYNONYMS`; las ramas propias eran código muerto, porque el léxico ya cubría esas palabras.
- **Tests:**
  - `test_translation_glossary_does_not_attach_outcomes_to_situations` exigía el glosario fijo; se sustituye por `test_translation_prompt_has_no_fixed_glossary_nor_outcomes`;
  - nuevo `test_rre_has_no_fixed_lateral_scoring_passages`.
- **R@5 en DEV:** 0.806, igual que la referencia.
- **A/B con Gemini (autorizada):** detalles en `.agents/ab_report_m0.md`.
  - Éxito: B 5/5, A 4/5. B responde 10 de 13 subconsultas con respaldo. K1 sale COMPLETA, con las 4 subconsultas respaldadas.
  - Coste: B tarda unas 2 veces más y gasta un 32 % más de tokens.
  - Defecto detectado en K2: el resumen verificado contradice un `sub_answer` en SIN_RESPALDO.
- **Pendiente:** M5 (coherencia del resumen con `sub_answers`), M6 (recuperación del shido por salir del área), validación normativa de los veredictos por el Product Owner, y la tabla `f1.3.x` → `P038` del RRE.

## 2026-12-04: cierre de calidad M0 (M5 y léxico de caída sentado)

- **Rama:** `refactor/m0-limpieza-ab`.
- **M5, `src/answer_verification.py`:**
  - si las frases de un `sub_answer` se retiran (`sin_frases_respaldadas` o `sin_cita_pertinente`) pero el resumen verificado conserva frases que citan un pasaje pertinente asignado a esa subconsulta por la recuperación (`matched_sub_ids`), la subconsulta toma esas frases del resumen y conserva el veredicto del modelo;
  - la cobertura queda con `source: "resumen_verificado"`;
  - las subconsultas omitidas o declaradas SIN_RESPALDO por el modelo no cambian, y sin `matched_sub_ids` el comportamiento es el de antes.
- **`src/domain_lexicon.py`:** `sitting` → «sitting buttock landing» y `seated` → «seated buttock landing». Las entradas españolas no cambian.
  - Motivo: el SOR 2026 valora como yuko la caída sobre los glúteos (P168-S188, P172-S189), y la subconsulta inglesa de K1 Q4 no los recuperaba.
  - Ampliar también las entradas españolas se descartó: hacía perder P172 en las narrativas multi-evento.
- **Tests:**
  - 5 de M5 en `tests/test_sub_answers_verification.py`;
  - `test_rre_seated_landing_retrieves_yuko_article`, con los interruptores RRE de producción.
- **Auditoría:** sección nueva en `.agents/ab_report_m0.md`, con K1 Q4 probablemente erróneo y K5 Q1 sin matiz.
- **Pendiente:**
  - repetir K1 (y K2) con Gemini para confirmar el veredicto con P168 (autorización aparte);
  - M6, recuperación del shido por salir del área;
  - validación del Product Owner.

## 2026-12-04: re-verificación con Gemini de K1 y K2 (autorizada; solo el brazo B)

- **K1, primera pasada:** ABSTAIN. El análisis lo hizo `gemini-flash-lite-latest` y V4 quedó en modo REDUCIDA, así que decidió el DIG completo (DIG-05/06/07/09). Es una incidencia del proveedor; la recuperación ya traía P168.
- **K1, repetición única:** COMPLETA, con `gemini-flash-latest` y verificador `gemini-3.8-flash`. **Q4 = CONDICIONAL: se otorga yuko**, citando P151 y **P168-S188**. Q4 recuperó P172, P167 y P168.
- **K2:** PARCIAL. Q2 = SI, respaldada directamente; Q1 = SIN_RESPALDO, declarada por el modelo. M5 no llegó a activarse en la ejecución real; queda cubierto por los tests.
- **Defecto nuevo:** la capa 1c de V4 retira frases que empiezan por un número de enumeración («4)», «Estado 4») como si fueran «cifras sin respaldo».
- **Pendiente:** corregir el falso positivo de la capa 1c, M6 (shido por salir del área) y la validación del Product Owner (condición de los 2 m con el yuko; K5 Q1).

## 2026-12-04: M8, dimensiones de decisión y nodo correlativo (estructural)

- **Validación del Product Owner (K5):** la luxación de pie está prohibida siempre; la consecuencia se gradúa por riesgo (escape posible o no) y el árbitro detiene el combate de inmediato. El SOR lo recoge en P161, P187 y P191.
- **`src/query_decomposition.py`:** regla 12 del prompt (control del combate y gradación de la consecuencia, como subconsultas implícitas) y decodificación de entidades HTML del modelo.
- **`src/rre_engine.py`:** `_correlated_nodes`, apartado paralelo del artículo citado por una remisión del grafo, con similitud de frase ≥ 0.5. El reparto equilibrado lo añade en las plazas sobrantes, antes del relleno global, con `correlated_from` y las subconsultas de su origen. Sin IDs, artículos ni sanciones en el código; hay test de cero hardcodeo.
- **Tests nuevos:** 4 en `tests/test_multi_event_budget.py` y 2 en `tests/test_query_decomposition.py`.
- **R@5 en DEV:** 0.806.
- **En vivo:** la recuperación queda confirmada (K5 trae P191, P187 y P161; K1 trae P172 y P168).
  - Respuestas degradadas por el proveedor: tiempo agotado en `gemini-flash-latest` (respuestas con lite) y en el verificador de K5.
  - Después, **HTTP 402: créditos de Gemini agotados**.
- **Pendiente:**
  - recargar los créditos y repetir K1 y K5 antes del merge;
  - defectos conocidos: modelo lite que cita IDs no entregados (K1), capa 1c con números de enumeración (M7), shido por salir del área (M6).

## 2026-12-04: modelos vigentes, espera ante 503 y re-verificación final de K1 y K5

- **`src/llm_provider.py`:** lista de modelos Gemini vigentes (fuera `gemini-2.5-flash`, `gemini-1.5-flash` y `gemini-1.5-pro`) y `call_with_503_backoff` (2 s → 4 s, mismo modelo, dentro del plazo; `LLM_503_BACKOFF=0` lo desactiva).
- **`src/ada_assistant.py`:** cascada analítica `gemini-flash-latest` → `gemini-3.5-flash-lite` → `gemini-4-hydrogen` → modelo base y Groq; espera ante 503 también en el verificador V4.
- **Tests:** 2 adaptados y 3 nuevos en `tests/test_llm_provider.py`. pytest completo: 1149 pasan, 0 fallan.
- **En vivo (clave nueva de nivel gratuito):** K1 y K5 **ABSTAIN**. `gemini-flash-latest` agota los 35 s en el análisis y en el verificador (V4 REDUCIDA); responde `gemini-3.5-flash-lite` y el DIG completo se abstiene (K1: DIG-05/06; K5: DIG-07). No hubo ningún 503.
- **Pendiente para el merge:** resolver la latencia del verificador y repetir K1 y K5. Opciones, por decidir:
  - subir `LLM_TIMEOUT_GEMINI_SECS` y el presupuesto del verificador;
  - cambiar `ADA_VERIFIER_MODEL` a un modelo más rápido.

## 2026-12-05: enrutador de proveedores en 3 niveles (sin llamadas reales)

- **`src/llm_provider.py`:** `gemini_free` (`GEMINI_API_KEY` o `GEMINI_API_KEY_FREE`) → `groq_free` → `gemini_paid` (`GEMINI_API_KEY_PAID`, opcional) → `local_fallback`.
  - Modelo por tarea (`task_model`): M1 `gemini-flash-lite-latest`; M3 y V4 `gemini-flash-latest`. Configurable con `LLM_MODEL_DECOMPOSITION`, `LLM_MODEL_SYNTHESIS` y `ADA_VERIFIER_MODEL`.
  - Guardia de Groq (`GROQ_MAX_INPUT_TOKENS=6500`, estimación local): un payload mayor salta Groq sin llamar.
  - Ante 503, una sola espera corta (2 s) antes de cambiar de nivel.
  - Trazabilidad en `llm_meta.tier`, `tier_trace` y `calls[].tier`.
- **`src/ada_assistant.py`:**
  - Se retira la cascada analítica (`ANALYTICAL_GEMINI_CANDIDATES`, `_ANALYTICAL_ROUTING`). El análisis es la tarea M3 y la descomposición la M1.
  - El verificador V4 pasa por el gestor de 3 niveles.
  - Al nivel 3 llega el prompt compactado a `PAID_FALLBACK_MAX_PASSAGES=8` pasajes (ContextVar `_PAID_PROMPT`).
- **`src/usage_tracker.py`:** `queries_by_tier`, `tier` por consulta y nivel del verificador en `usage_metrics.json`.
- **Configuración y documentación:** `docker-compose.yml` (`ADA_QUERY_DECOMPOSITION=1`, `GROQ_MODEL`, `GROQ_MAX_INPUT_TOKENS`, `PAID_FALLBACK_MAX_PASSAGES`), `CLAUDE.md` y `.agents/CONTRACTS.md`. `tests/conftest.py` vacía también `GEMINI_API_KEY_FREE` y `GEMINI_API_KEY_PAID`.
- **Tests:** nuevo `tests/test_llm_tier_router.py` (transiciones 1→2 en M1, 1→3 por la guardia, degradación sin clave de pago, política manual, trazabilidad y compactación en ADA). Se reescribieron los tests de la cascada analítica. Ninguna llamada real a Gemini ni Groq.
- **Pendiente:**
  - `.env.example`: no se pudo leer (regla de secretos `.env.*`); hay que añadir las variables nuevas a mano o autorizar su edición.
  - `GROQ_MODEL` por defecto se mantiene en `openai/gpt-oss-120b`: el código y sus pruebas marcan `llama-3.3-70b-versatile` como retirado. Se puede fijar en `.env` si se quiere.
  - **Todo listo, a la espera solo de la prueba final en vivo de K1 y K5** cuando se active la cuota de pago (`GEMINI_API_KEY_PAID` en `.env`).


## 2026-12-05: verificación final en vivo de K1 y K5 (autorizada)

- **`docker-compose.yml`:** `LLM_MAX_OUTPUT_TOKENS: "8192"` (auditoría del 2026-12-02; antes la síntesis seguía en 4096 porque nunca se fijó) y `LLM_TIMEOUT_GEMINI_SECS: "60"`. Sin cambios en `src/`.
- **En vivo, clave de Gemini recargada, nivel `gemini_free`:**
  - **K1:** SUCCESS.
  - **K5:** con 4096 se truncó; con 8192 y 35 s agotó el plazo; con 8192 y 60 s, **SUCCESS** (56 s, 22.085 tokens, DIG sin fallos y 5 subconsultas RESPALDADAS).
  - Detalle en `.agents/ab_report_m0.md`.
- **Estado:** rama lista para el merge a `main`, pendiente de la aprobación expresa del Product Owner y de la revisión del `git diff` por QA.
- **Al desplegar en Oracle Cloud:** las dos variables van en `docker-compose.yml`, que tiene prioridad sobre `env_file`. Si el `.env` de producción las define, deben coincidir (8192 y 60).

## 2026-12-05: segunda auditoría QA, M6 (parcial) y H5 (sin llamadas reales)

- **Auditoría:** `docs/audits/AUDITORIA_QA_SEGUNDA_2026-12-05.md`.
  - El Product Owner decide que H1 (documentos complementarios) queda fuera de este merge.
  - Criterio H2: salir sin ser forzado = shido (Art. 18.1.1-5); salir empujado o forzado = mate, sin shido.
- **`src/domain_lexicon.py` (M6):**
  - salir, sale, forzado, empujado, step(s), stepping, pushed, forced, forces y push → «go outside contest area», y en forzado y empujado también «intentionally»;
  - mat → «tatami contest area»;
  - «area» sola deja de activar el dominio TATAMI_CONTEST_AREA, que añadía «dimensions metres» y traía el apartado de medidas.
  - **Sin IDs de pasaje.**
- **Recuperación local sin LLM:**
  - Recuperan el Art. 18.1.1-5 (P177): «empujado» (ES) y «to avoid an attack».
  - **Siguen fallando** K2 (global y por subconsultas), «pushed out», «forces the opponent outside» y «both step out … grip fight». Quedan como `xfail`.
  - Causa: P177 es un pasaje largo que el canal denso no sitúa.
  - Con «penalty → shido» K2 y «pushed» sí pasaban, pero se retiró: viola el invariante de `tests/test_audit_critical_cases.py`, según el cual la expansión no adelanta la sanción.
  - R@5 DEV sigue en **0.806**, sin cambios por consulta.
- **`src/answer_verification.py` (H5):**
  - conectores colgantes («A continuación,», «Sin embargo,», «However,»…) se quitan solo en los campos podados, y los dos puntos o comas finales pasan a punto;
  - se retira del resumen la frase que pertenece solo a una subconsulta y contradice su veredicto: una afirmación absoluta frente a NO, o una afirmación sobre una subconsulta que el modelo declaró SIN_RESPALDO;
  - si la respuesta es PARCIAL, el resumen termina con la nota de alcance `PARTIAL_SCOPE_TEXT`.
- **Tests:** nuevo `tests/test_area_exit_retrieval.py` (5 `xfail`); pytest completo: 1217 pasan, 0 fallan, 21 omitidas, 5 `xfail` y 13 nuevos en `tests/test_sub_answers_verification.py`.
- **Pendiente:** pruebas de aceptación en vivo cuando el Product Owner las autorice; M6 completo (canal denso o unidades de artículo); H4 y H6 en real.

## 2026-12-05: corrida de cierre QA (K2, K3, K4 y 2 inéditas; autorizada)

- **Informe:** `docs/audits/AUDITORIA_QA_CIERRE_2026-12-05.md`. Datos: `data/eval/m0_limpieza_2026_12_04/live_cierre_k2_k3_k4_n1_n2.json`.
- **Resultados:** K2 y K4 SUCCESS (COMPLETA). K3 ABSTAIN: el verificador agotó 35 s (`ADA_VERIFIER_TIMEOUT_SECS`). N1 y N2 ABSTAIN: la síntesis agotó 60 s en el nivel gratuito.
- **Dictamen:** no listo para el merge; bloquea la latencia (H6), no la arquitectura.
- **Siguiente paso:** decisión del Product Owner sobre los plazos del verificador y sobre el nivel de pago o un modelo más rápido; después, repetir solo K3, N1 y N2.
- **M9 registrada en el BACKLOG:** segmentación granular del Art. 18.1.x, después del merge.

## 2026-12-05: plazos, razonamiento acotado y segunda corrida de cierre (K3, N1 y N2; autorizada)

- **`docker-compose.yml`:** `LLM_TIMEOUT_GEMINI_SECS=75`, `ADA_VERIFIER_TIMEOUT_SECS=60` y `GEMINI_THINKING_BUDGET=${GEMINI_THINKING_BUDGET:-1024}`.
- **`src/llm_provider.py`:**
  - `gemini_thinking_budget()` (1024 por defecto) se aplica como `thinking_budget_override` solo a Gemini en las tareas de síntesis y verificación;
  - un presupuesto explícito de la llamada tiene prioridad;
  - un valor negativo deja decidir al modelo;
  - no afecta a M1 ni a Groq.
- **Tests:** 4 nuevos en `test_llm_tier_router.py`; `test_verifier_budget_and_timeouts.py` espera 1024. pytest completo: **1222 pasan, 0 fallan**, 21 omitidas, 5 `xfail`.
- **En vivo:** K3, N1 y N2 dan **SUCCESS** (COMPLETA, 21–24 s, DIG sin fallos). La síntesis tarda 13–17 s y el verificador 5–7 s. Datos en `live_cierre2_k3_n1_n2_thinking1024.json`.
- **Para validar por el Product Owner:**
  - N1 no menciona waza-ari-awasete-ippon (dos waza-ari);
  - criterio de waza-ari por ángulo en N1;
  - K3 deja restos de puntuación (`,,.`) tras reparar citas.
- **Estado:** listo para el merge, a falta de la validación normativa del Product Owner, su aprobación expresa y la revisión del diff por QA.
- **`.env.example`:** añadir a mano `GEMINI_THINKING_BUDGET` y `ADA_VERIFIER_TIMEOUT_SECS` (archivo protegido para Claude).

## 2026-12-07: M9a, manifiesto multifuente e ingesta Padre-Hijo (rama `refactor/m9a-manifiesto-padre-hijo`, sin llamadas reales)

- **Manifiesto:** `config/corpus_manifest.json` con 8 PDF y su SHA-256 real:
  - nivel 1: `SOR_2026_08_14` (coincide con `corpus_config`);
  - nivel 2: `EXPLANATORY_GUIDE`;
  - nivel 3: los 6 complementarios.
  Cada documento trae `aliases` (para referencias entre documentos), `badge` (para M9d) y `segmentation` (`headings` o `page`).
- **`src/corpus_manifest.py` (nuevo):** valida la estructura y recalcula el SHA-256 por bloques. `verify_at_startup()` corre una vez por proceso desde `DataContext`. Por defecto informa; con `CORPUS_MANIFEST_STRICT=1` bloquea; con `CORPUS_MANIFEST_VERIFY=0` se desactiva.
- **`src/domain_lexicon.py`:** `JAPANESE_TERMS` (glosario romaji → EN/ES) y `SANCTION_TERMS`. Solo etiquetan chunks en la ingesta; no expanden consultas.
- **`scripts/build_parent_child_index.py`:**
  - encabezados por estilo tipográfico (tamaño y negrita) y numeración;
  - cabeceras y pies se quitan por repetición de posición;
  - las tablas son atómicas;
  - la guía se trocea por diapositiva, así texto, rótulos y gráfico quedan en el mismo padre, y las páginas solo gráficas se unen al caso anterior;
  - `has_diagram`, `diagram_count` y `diagram_pages` en cada chunk;
  - `cross_references` por regex, resueltas contra etiquetas (RESUELTA, PREFIJO, CONTENEDOR o INFERIDA_PRIMARIA);
  - `search_keywords` ES/EN/JP;
  - índices `indices.json`, `bm25_index.json` y `children.faiss` (all-MiniLM-L6-v2 local).
- **`scripts/audit_chunks.py`:** relee los PDF. Resultado en `data/derived/parent_child_v1/audit_report.json`: 0 errores, 0 avisos; 100 % de páginas útiles y 100 % de líneas de contenido; 0 huérfanos y 0 truncados; 174 de 174 páginas ilustradas indexadas.
- **Tests:** `test_corpus_manifest.py` y `test_parent_child_index.py`. `tests/conftest.py` añade la marca `live` y la opción `--run-live`; sin ella la suite es offline.
- **Sin cambios en el flujo de respuesta.** El RRE todavía no consume esta capa (M9b).
- **Validación normativa del Product Owner para N1 (para M9c):**
  - waza-ari-awasete-ippon sigue vigente en el SOR 2026 (2 waza-ari = ippon);
  - waza-ari: caída sobre el costado o con la espalda parcial (≥ 90°);
  - yuko: caída sobre glúteo, cadera o costado bajo (< 90°, por ejemplo glúteo y codo).

## 2026-12-07: M9b, canal Padre-Hijo en el RRE (rama `refactor/m9b-recuperacion-padre-hijo`, sin llamadas reales)

- **`src/parent_child_retriever.py` (nuevo):**
  - `ParentChildIndex` (datos cacheados por proceso, unos 50 MB) y `ParentChildChannel` (proyección padre SOR → pasajes del corpus por página y encabezado);
  - BM25 y denso por producto interno sobre `children_dense.npy`, la misma matriz que `children.faiss` (producción no tiene faiss);
  - RRF de hijos → padre → remisiones.
- **`src/rre_engine.py`:**
  - canal sumado a la fusión con peso `PC_CHANNEL_WEIGHT=0.15` (`RRE_PARENT_CHILD_WEIGHT` lo ajusta; a 0.2 o más se rompen 3 tests de multievento);
  - `retrieve()` devuelve `parent_child` (padres con texto completo, `cross_reference_expansion`, `auxiliary` de nivel 2-3) y `parent_chunk_ids` en cada evidencia;
  - en multievento equilibrado, las plazas sobrantes 1b reciben los pasajes remitidos;
  - con 5+ subconsultas: 2 saltos de remisión y hasta 5 contextos de la guía.
- **`src/query_decomposition.py`:** `DEFAULT_MAX_SUBQUERIES` = 7.
- **`scripts/build_parent_child_index.py`:** usa el tokenizador de `src/parent_child_retriever.py` y guarda también `children_dense.npy`.
- **Medidas:** R@5 DEV 0.758 → 0.790 (B2-MUL-004 gana en las dos filas). Los `xfail` de M6 siguen abiertos.
- **Pendiente para M9c:** que ADA use `parent_child.parents` (texto completo) y `parent_child.auxiliary` (nivel 2-3) en el prompt, con la jerarquía de autoridad.

## 2026-12-07: M9c, razonamiento arbitral multifuente (rama `refactor/m9c-razonamiento-arbitral`, sin llamadas reales)

- **`src/ada_assistant.py`:**
  - `auxiliary_context()` toma de `parent_child.auxiliary` los padres de nivel 2 (Guía Explicativa) y 3 (complementarios), nivel 2 primero, hasta 5 y 1.200 caracteres cada uno; van en un bloque propio del prompt, etiquetado por autoridad;
  - el contrato añade `doctrine_quotes` solo si hay bloque auxiliar; V4 recibe esos pasajes (`support_passages`);
  - directrices por tema (`query_topics`, términos de `domain_lexicon`): 15 jerarquía (si hay bloque auxiliar), 16 ventaja unilateral / secuencia viciada (puntuación + sanción), 17 integridad del sistema de puntuación (puntuación);
  - el resultado añade `auxiliary_context` (sin texto; `quoted` si V4 validó una cita literal).
- **`src/answer_verification.py`:**
  - `support_passages`: citas literales de nivel 2-3 validadas como las del SOR, pasadas al verificador con cabecera de autoridad; su texto deja de contar como huella SHADOW en DIG-08. Sin cita SOR pertinente sigue la abstención;
  - `tidy_punctuation()` al final de la verificación: `,,.` → `.`, «regido por y.» → «regido.».
- **Decisiones:**
  - la validación N1 va en forma estructural (regla 17): AUD-01 (`test_audit_critical_cases`) prohíbe conclusiones por consulta en la política del prompt, y el Art. 15 literal define como yuko «Side landing (90 degrees) or more to the front landing», que choca con «yuko < 90°». Queda para el PO;
  - el divisor heurístico multievento sin M1 sigue en 5 subconsultas (con 7 se pierde el Art. 8 en el test dorado de la narración «run-on»); M1 usa 7.
- **Tests:** `tests/test_m9c_arbitral_reasoning.py` (29, offline).

## 2026-12-07: M10b, gobierno de roles documentales (rama `refactor/m10b-gobierno-roles`, sin llamadas reales)

- **Orden aprobado:** M10b → M10a → M10c → M10d (UI, Antigravity).
- **`config/corpus_manifest.json` (esquema 1.1):**
  - `authority_levels` es la tabla única de roles: 1 NORMA_PRIMARIA (TIER_1, decisorio y citable), 2 DOCTRINA_INTERPRETATIVA (TIER_3), 3 REGLAMENTO_COMPLEMENTARIO (TIER_2);
  - cada documento declara `role`, `catalog_id` y `mirror_catalog_ids`.
- **`src/corpus_manifest.py`:** `role_table()`, `level_role()` y `catalog_links()` (OFFICIAL/MIRROR). Para el esquema 1.1 se validan la tabla (solo el nivel 1 es decisorio), el rol por nivel y la unicidad de los ids del catálogo.
- **`src/document_validator.py`:**
  - `apply_manifest_governance()`: alinea la autoridad de las filas oficiales con la tabla;
  - `superseded_mirrors`: las copias KUN-DIS/ETH/QSY-001 quedan NO_ELEGIBLE en `validate_document_eligibility` y en `build_certified_bundle`, así que no llegan al prompt; SHADOW no cambia;
  - además: `role_for()` y `governance_report`.
- **Avisos:** el hash de DOC-SOR-2026-08 en el CSV no coincide con el manifiesto; LA28 FAQ no tiene `catalog_id`. No se toca el CSV sin orden.
- **Precisiones del PO para lo siguiente:**
  - M10a consume `role_table()` y añade variantes conceptuales en inglés a la consulta densa;
  - M10c: una rama sin respaldo dice expresamente que no hay regulación expresa, con el resumen neutral, sin omitir la rama ni forzar citas.
- **Tests:** `tests/test_m10b_document_roles.py` (offline).

## 2026-12-07: M10a, recuperación estratificada y bilingüe (rama `refactor/m10a-recuperacion-estratificada`, 0 llamadas a API)

- **`src/parent_child_retriever.py`:**
  - el estrato de cada padre sale de `corpus_manifest.level_role()`: un rol decisorio es PRIMARIA y los demás COMPLEMENTARIA;
  - `score_children()` puntúa todos los hijos una vez (BM25 y la matriz hijos × variantes); `rank_strata()` toma el top 30 por canal y aplica la RRF dentro de cada estrato. No hay índices nuevos;
  - admisión: la similitud del mejor hijo debe ser ≥ max(`PC_COMP_ALPHA`·mejor SOR, `PC_COMP_MIN_SIM`), con un máximo de `aux_top`. Sin vectores se usa BM25 relativo (`PC_COMP_MIN_BM25`);
  - `query_variants()`: `technical_en` (léxica y densa), `original_es` (léxica, sin palabras funcionales, solo estrato complementario), `lexicon_en` (proyección ES↔EN con `domain_lexicon`, ambos estratos) y `concept_en:<dominio>` (consulta más lemas canónicos, densa, solo estrato complementario);
  - BM25 por término una sola vez (`bm25_term_scores`); cada estrato suma sus términos;
  - se eliminan `rank_children` y `_dense_ranking`, que dejaron de usarse.
- **`src/rre_engine.py`:**
  - `_parent_child_variants()` codifica las variantes densas y reutiliza el vector técnico;
  - `retrieve(..., pc_aux_top)`: las consultas amplias piden 5;
  - el payload añade `admission` y `variants`;
  - en multievento, `aux_ref` se renumera AUX-1..n.
- **Calibración en DEV** (scratchpad `m10a_calib.py`; solo `dev.jsonl` y `diag_retrieval_dev.json`):
  - con las cuatro variantes en el estrato SOR se perdía B2-MUL-004/DICT (0.774), y la original ES desplazaba el Art. 14.2 (P167) en `test_head_actions_reasoning_regression::test_06`. La original ES y las conceptuales pasan a ordenar solo el estrato complementario: R@5 vuelve a 0.790 y test_06 pasa;
  - α = 0.70 y mínimo 0.50 dan 34 de 62 consultas respondibles con complementario; en fuera de dominio queda 1 de 50 candidatos (heel hook IBJJF, 0.504), y «VAR no futebol» queda en 0.
- **Siguiente:** M10c (forma de consulta y ramas sin respaldo con aviso expreso). ADA aún no muestra `aux_ref` en el prompt.
- **Tests:** `tests/test_m10a_stratified_retrieval.py` (17, incluido R@5 DEV ≥ 0.790).

## 2026-12-07: M10c, escenarios por rama y V4 con marcas `[AUX-n]` (rama `refactor/m10c-escenarios-aux`, 0 llamadas a API)

- **`src/query_decomposition.py`:** `query_shape(query)` devuelve `{type, branches, connector}`. Es determinista, solo con conectores lingüísticos ES/EN; las ramas son fragmentos literales («si X … si no» genera la rama «no (X)»).
- **`src/ada_assistant.py`:**
  - `auxiliary_context` asigna `aux_ref` AUX-1..n en el orden entregado y `role` (del RRE M10a; de respaldo, según el nivel);
  - `auxiliary_prompt_block` muestra `[AUX-n] ROL — título — encabezado (pág.; nivel; fuente chunk_id)`;
  - `complementary_sources_rule()` es la nueva regla 11 (COMPLEMENTO-n informativo, AUX-n citable en el texto solo con cita literal en `doctrine_quotes.aux_ref`, prevalencia del SOR). `arbitral_guidelines(topics)` ya no lleva la 15;
  - `scenarios_prompt(shape)` (regla 18) y `SCENARIOS_KEY_TEXT` solo con V4 y forma no SIMPLE;
  - `analysis_schema()` añade al esquema de Gemini `doctrine_quotes` y `scenarios` (obligatorio);
  - el resultado expone `structured_answer.scenarios` (si V4 los verificó) y `query_shape`.
- **`src/answer_verification.py`:**
  - `aux_refs()`; `_support_quotes` acepta `aux_ref`;
  - `_validate_aux_marks` retira las marcas sin cita y las frases que solo se apoyaban en ellas, y deja `citations` solo con SOR;
  - `_sentence_line` añade «(cites: …)» y `SOURCE_NOTE`; la cabecera de cada pasaje de apoyo lleva su marca AUX;
  - `verify(..., query_shape)`: veredictos de escenario como campos virtuales (`scenarios.i`); `_finalize_scenarios` (NO_EXPRESS_REGULATION, ramas añadidas); `_scenario_summary_coherence`, con un umbral de nombrado de rama del 0.6 sobre palabras de contenido sin tildes;
  - registro: `scenario_coverage`, `summary_neutral_lead`.
- **Tests:**
  - nuevo `tests/test_m10c_scenarios_and_aux_verification.py` (32);
  - `tests/test_m9c_arbitral_reasoning.py` se ajusta al nuevo contrato (marca `[AUX-n]`, regla 11 unificada).
- **Pendiente:**
  - la UI (M10d, Antigravity) debe pintar `scenarios` y las marcas `[AUX-n]` (`auxiliary_context[].aux_ref`);
  - DEV real con LLM no medido (0 tokens).

## 2026-12-07: M10d, presentación de escenarios y marcas `[AUX-n]` por rol (rama `refactor/m10d-ui-escenarios`, 0 llamadas a API)

- **`app.py`:**
  - eliminado el monkey-patch `_capture_ada_aux` sobre `engine.ada.analyze_situation`: lee `res.get("auxiliary_context") or []` directamente desde `RagEngine.query()`;
  - `_citation_context` incluye `trazabilidad` como respaldo de `build_targets` y añade `auxiliary` (`_cr.build_auxiliary_targets(...)`); `_rich_html` pasa `auxiliary=ctx.get("auxiliary")` (y limpia marcas `[AUX-n]` con `_cr.strip_aux_marks` cuando `ADA_CITATION_UI=0`);
  - `_render_scenarios_block` y `_scenario_card_html` renderizan las tarjetas `CONTRAST`/`CONDITIONAL` (`.scenario-card`, `.scenario-supported`, `.scenario-unsupported`) inmediatamente después del resumen neutral, con su condición (si aporta detalle distinto al título), veredicto enriquecido y distintivos de citas (`SOR` y `AUX-n`);
  - `_render_citation_pills` incluye citas de `sub_answers` y `scenarios` en `cited_text` para generar sus píldoras auxiliares.
- **`src/answer_presentation.py`:** `SCENARIO_LABELS`, `scenario_label()`, `scenarios_view()` y `has_scenarios()` (sin dependencias de Streamlit ni vocabulario de dominio).
- **`src/citation_render.py`:** `ROLE_LABELS`, `role_display_label()`, `strip_aux_marks()`, `build_auxiliary_targets()` y resolución de `[AUX-n]` en `render_rich_text()` como distintivo `📘 <Rol> · Pág. N` (`.ijf-cite-aux`), limpiando marcas sin respaldo; `build_auxiliary_pills()` muestra la etiqueta de `role` y admite respaldo por `aux_ref` en texto/escenarios manteniendo compatibilidad con M9d.
- **Tests nuevos:** `tests/test_m10d_ui_scenarios_and_aux.py` (offline, 0 llamadas a API).
- **Revisión (Claude, 2026-12-07):**
  - `scenarios_view` decide si la rama tiene respaldo por `status` de V4 (`RESPALDADO` / `SIN_REGULACION_EXPRESA`), no por la frase del veredicto; sin `status`, una rama sin veredicto o sin citas cuenta como sin respaldo;
  - `citation_render.role_display_label` resuelve nivel → rol con `corpus_manifest.level_role()` (tabla única M10b); se elimina `_LEVEL_ROLE_FALLBACK`;
  - 2 tests nuevos en `tests/test_m10d_ui_scenarios_and_aux.py`.

## M11 + cierre de higiene M10 (2026-12-07, rama `refactor/m11-eficiencia-tokens`, Claude)

- **Fase 1:**
  - `docker-compose.yml` declara `ADA_VERIFICATION_V4=1`, `ADA_TARGETED_REASSEMBLY=1` y `ADA_SEMANTIC_CACHE=1`;
  - `.env.example` no se tocó (no se leen archivos `.env*`): el PO debe añadir esas variables a mano en su `.env` local;
  - versión v1.6.0 (2026-12-07): `src/app_version.py`, cabecera de `CHANGELOG.md`, `README.md`, `docs/deployment/RELEASE_v1.6.0_2026-12-07.md` y la guía de uso (metadatos de versión en `docs/guides/fuente/`, PDF regenerado con `generar_pdf.py`; el contenido de la guía no se revisó para M9-M11);
  - código muerto retirado: `_build_deterministic_arbitration_brief` (ADA, sin referencias), `answer_presentation.has_scenarios` (solo lo usaba un test) y `query_decomposition.SHAPES` (sin uso).
- **M11a** (`answer_verification.py`):
  - el verificador LLM recibe de cada pasaje citado solo la ventana de sus citas: oración citada ±`ADA_VERIFIER_WINDOW`=2 oraciones y la primera oración (encabezado), con `[…]`;
  - si una cita no se localiza literalmente, se envía el pasaje completo; las excepciones candidatas siguen en su bloque;
  - medido sobre los pasajes SOR reales, citando la oración central: −65 % de caracteres en los 240 pasajes de 8 o más oraciones y −57 % en todos;
  - los ids inexistentes ya se retiraban en Python antes del verificador (capa 1b); queda cubierto por un test;
  - `verification.verifier_context` registra los caracteres enviados frente al total.
- **M11b** (`parent_child_retriever.py`):
  - un padre auxiliar largo (más de 600 palabras o más de `PC_AUX_MAX_CHARS`) se entrega como ventana: encabezado + hijo admitido + oraciones de excepción del padre + hijos contiguos, hasta 1200 caracteres;
  - en los 169 casos reales (18 padres largos), el hijo admitido está presente en 163 (antes 65, por el corte del principio);
  - media de 911 caracteres frente a 1200 (−24 %).
- **M11c** (`answer_presentation.py`, `ada_assistant.py`):
  - el bloque de condiciones omite las frases ya dichas en el desglose por subconsulta (≥80 % de palabras de contenido y sin citar otro pasaje);
  - el contrato de `sub_answers` prohíbe repetir en `conditions_and_exceptions` lo integrado en una respuesta.
- **M11d** (`query_decomposition.py`, `ada_assistant.py`, nuevo `semantic_cache.py`):
  - **Viñetas:** con 2 o más viñetas explícitas (•, -, 1., a)…), descomposición determinista sin la llamada M1 (2,7k caracteres de prompt más su salida JSON); solo se traduce la consulta, y si la traducción conserva las viñetas cada subconsulta lleva su inglés técnico.
  - **Caché semántica:**
    - reutiliza respuestas certificadas (SUCCESS + PERMITIR) con coseno ≥ 0,94 (all-MiniLM del RRE);
    - exige mismo idioma, mismo `top_k`, mismas cifras y mismas negaciones;
    - LRU de 256 entradas en memoria, ligada a la edición del corpus.
- **Tests:** `tests/test_m11_token_efficiency.py` (26, incluido R@5 DEV ≥ 0,790).
- **No verificado:** el ahorro de tokens por consulta en vivo. Offline solo se mide el texto de entrada; el objetivo de ~70 % sigue pendiente de una medición autorizada con API.

## M11 post-release a M11g (2026-12-07, en `main`): correcciones por casos en vivo

- **Desviación de protocolo:** se hicieron directamente en `main` (CLAUDE.md lo prohíbe). Queda registrado para QA.
- **M11 (`450f7f3`, `dc78563`):** `query_decomposition.focused_context()`. Cada subconsulta en viñeta conserva solo las cláusulas de la narración con más términos en común con su pregunta (los actores no cuentan), con un tope de 40 palabras después del foco. Se amplía el léxico ES/EN: costado, codo, inmovilizar.
- **M11e (`f85ddce`, `94829ca`):** `TEMPORAL_PRECEDENCE_RULE` en `sub_answers_prompt` y en la metodología multievento. Si un pasaje entregado establece que un hecho anterior termina el combate, los hechos posteriores solo se evalúan como supuesto alternativo (CONDICIONAL). V4 acepta esa aclaración.
- **M11f (`e31a9ae`, `95c52d0`):**
  - deducción de efectos implícitos de estado, encadenados solo si cada eslabón tiene pasaje citado; V4 juzga cada eslabón contra su propio pasaje;
  - `subquery_context()` y `temporal_constraints()` propagan el límite de tiempo de la historia a las subconsultas de interrupción o resultado;
  - `TEMPORAL_LIMIT_TERMS` y `OUTCOME_INTERRUPTION_TERMS` se centralizan en `domain_lexicon`.
- **M11g (`a306869`, `679780c`):**
  - `_temporal_span()` propaga solo la expresión temporal, no el segmento entero: «Cadete» arrastraba P188 y desplazaba P153;
  - léxico de fin de tiempo: bocina, campana, horn, buzzer, gong, reglamentario, prórroga;
  - sondeo offline: Q1 recupera P153 (Art. 8) en primer lugar.

## M11h (2026-12-08, rama `fix/m11h-tipicidad-sanciones`, Claude)

- **Caso del PO:** el uso de la cabeza sin clavarse se respondía con hansoku-make en junior y senior.
- **Diagnóstico:**
  - la recuperación entrega bien el Art. 18.1.4 (shido solo en cadetes), el Art. 18.2.1 (head diving → hansoku-make) y la Guía pág. 50 («head and shoulder… allowed»);
  - el fallo estaba en la síntesis: aplicaba la sanción por analogía y daba por válida la Guía pág. 61, criterio no vigente (hansoku-make por la defensa con la cabeza en todas las categorías).
- **`src/ada_assistant.py`:**
  - regla 4, cláusula «Tipicidad de las Sanciones»: conducta con todos sus elementos, dentro de su ámbito; si nada la sanciona, «sin sanción expresa en el SOR vigente»;
  - regla 11, cláusula «Vigencia»: solo rige el SOR 2026-08; lo complementario que no está en el SOR o lo contradice se descarta y se indica en `limitations`; se admite la doctrina aclaratoria.
- **`src/answer_verification.py`:** `PROMPT` (sanción atribuida a una conducta a la que le falta un elemento) y `SUPPORT_NOTE` (lo que solo está en el nivel 2-3 no respalda la frase).
- **Tests:** `tests/test_m11h_tipicidad_vigencia.py` (6, offline, sin términos de casos). pytest `-m "not live"`: 1441 pasan, 21 se omiten, 5 xfailed, 0 fallan.
- **Informe:** `docs/audits/INFORME_M11H_TIPICIDAD_VIGENCIA_2026-12-08.md`.
- **Criterio del PO (2026-12-08):** el SOR vigente es el de agosto de 2026; los complementarios solo complementan, y lo que se salga de lo vigente no se usa.
- **Verificación en vivo** (autorizada por el PO y el arquitecto; Gemini `gemini-flash-latest`; verificador `gemini-3.8-flash`; `ADA_SEMANTIC_CACHE=0`). Resultados en `data/eval/m11h_cabeza_2026_12_08/`:
  - **C1** (tori senior, cabeza y hombro, sin clavarse): SUCCESS, sin sanción (no es *dive*, Art. 18.2.1). ✅
  - **C2** (uke junior, defensa con la cabeza): SUCCESS PARCIAL. El shido solo está tipificado para cadetes y no se extrapola; la Guía p.61 (hansoku-make) aparece en `limitations` como doctrina auxiliar no vigente. ✅ Matiz: dice «carece de respaldo» en vez de «sin sanción expresa en el SOR vigente».
  - **C3** (uke cadete): SUCCESS. Shido PS34 (Art. 18.1.4) y puntuación para tori si corresponde. ✅
  - **C4** (head diving), primera corrida: hansoku-make, pero presentaba el shido de cadetes como excepción por categoría. ⚠️ Motivó la regla de concurrencia.
- **Concurrencia y especialidad** (misma rama):
  - ADA, regla 4: una disposición especial solo desplaza a la general si regula la MISMA conducta; nunca se presenta la sanción menor de otra conducta como excepción o atenuante de una infracción grave general;
  - V4, punto 2: una regla especial presentada como excepción de otra conducta no tiene respaldo;
  - tests: 2 más en `tests/test_m11h_tipicidad_vigencia.py` (8 en total, sin términos de casos). pytest `-m "not live"`: 1443 pasan, 21 se omiten, 5 xfailed, 0 fallan.
- **C4 en vivo, tras la concurrencia:** SUCCESS, `PERMITIR`, `COMPLETA`. Hansoku-make directo (Art. 18.2.1): ippon para el adversario y el atleta puede seguir en la competición. Ya no aparece el shido de cadetes como excepción. ✅
  - Pero lo corrigió **V4**, no el generador: Gemini volvió a escribir 3 frases con la excepción de cadetes («la sanción está condicionada por la categoría de edad…», «Escenario B: Competiciones Cadetes…») y V4 las retiró por la regla nueva (6 elementos retirados).
  - Residuo: `normative_basis` sigue citando el Art. 18.1.4 punto 33 como «norma especial para competiciones cadetes», sin aclarar que es otra conducta, y la respuesta no dice expresamente «no depende de la categoría».

## M11i (2026-12-08, rama `fix/m11i-vigencia-estricta-y-premisas`, Claude)

- **`src/ada_assistant.py`:**
  - regla 11, vigencia estricta: la sanción, infracción o prohibición no tipificada en el SOR vigente no se menciona en `summary`, `normative_basis`, `conditions_and_exceptions`, `extended_analysis`, `sub_answers` ni `scenarios`, ni como regla aplicable ni como alternativa; la discrepancia va solo en `limitations` («carece de tipificación en el texto vigente»);
  - regla 5, fidelidad a premisas negativas: una condición que el usuario excluye expresamente no se desarrolla como hipótesis principal, ni como escenario propio, ni al inicio de `summary`; solo se cita para delimitar que no aplica.
- **`src/answer_verification.py`:**
  - `PROMPT`: una frase fuera de `limitations` con una sanción que solo está en el nivel 2-3 no tiene respaldo, aunque diga que el SOR no la contiene; desarrollar la condición excluida como hipótesis principal tampoco tiene respaldo;
  - `_sentence_line` marca `(section: limitations)` solo en las frases de `limitations`.
- **Tests:** `tests/test_m11i_vigencia_premisas.py` (8, offline, sin términos de casos). pytest `-m "not live"`: 1451 pasan, 21 se omiten, 5 xfailed, 0 fallan.
- **En vivo** (autorizada; `gemini-flash-latest`; `ADA_SEMANTIC_CACHE=0`; `data/eval/m11i_vigencia_premisas_2026_12_08/`), consulta junior «uke apoya la cabeza… SIN HACER PUENTE Y sin clavarse»:
  - SUCCESS, `PERMITIR`, PARCIAL, 26,8 s, 3 frases retiradas por V4;
  - ✅ no menciona el hansoku-make de la Guía p.61 en ningún campo;
  - ✅ el puente (Art. 14) solo aparece para delimitar que no aplica, no como hipótesis principal;
  - ✅ conclusión: el shido de defensa con la cabeza es exclusivo de cadetes (Art. 18.1.4, P189) y en junior «la acción defensiva no genera sanción disciplinaria».
- **Pendiente:**
  - resto de puntuación «(como yuko por cuello según).» tras la poda;
  - validación del PO sobre «yuko por caída sobre el cuello»;
  - Q1 y Q3 `SIN_RESPALDO` → PARCIAL;
  - «Art. Article 14» duplicado.
