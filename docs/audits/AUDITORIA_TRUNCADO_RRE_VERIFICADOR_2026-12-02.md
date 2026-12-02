# Auditoría de solo lectura — truncado LLM, recuperación RRE y falsas abstenciones (2026-12-02)

**Alcance:** `src/`, `app.py`, `docker-compose.yml`. Sin cambios en código. Sin llamadas a Gemini/Groq.
**Evidencia propia:** lectura de código + diagnóstico RRE local sin red (scripts en el scratchpad de la sesión, fuera del repo) + `pytest` de línea base.
**Configuración de producción leída de `docker-compose.yml`:** `LLM_JSON_MODE=1`, `LLM_JSON_SCHEMA=1`, `ADA_UNIFIED_ANSWER=1`, `DIG_V3=1`, `DIG06_REFS=1`, `DIG_11_SUBORDINATE=1`, `RRE_CHANNEL_CHAMPIONS=1`. `ADA_VERIFICATION_V4` no figura en el compose; el código `sin_respuesta_respaldada` solo lo emite V4, así que **se infiere** que está activo vía `.env` (no leído, por política).

---

## 1. Mapa arquitectónico real (líneas)

| Capa | Módulo | LOC | Nota |
|---|---|---|---|
| Presentación | `app.py` | 3611 | Monolito UI (CSS inline, visor PDF, feedback, historial) |
| Síntesis | `src/ada_assistant.py` | 2193 | Orquestador: traducción, RRE, multi‑evento, prompt, enrutado de modelos, reintento JSON, DIG/V4 |
| Recuperación | `src/rre_engine.py` | 1907 | RRF léxico+denso+cláusulas + ~220 líneas de reglas temáticas fijas |
| Síntesis | `src/response_structurer.py` | 834 | Parser **tolerante** de JSON (distinto al del DIG) |
| Síntesis | `src/decision_integrity.py` | 806 | DIG‑00…12, `parse_answer` estricto |
| Datos | `src/domain_lexicon.py` | 792 | Sinónimos ES/EN centralizados |
| Presentación | `src/feedback_manager.py` | 604 | |
| Síntesis | `src/llm_provider.py` | 472 | Clientes Gemini/Groq por `urllib`, sin streaming |
| Síntesis | `src/citation_render.py` / `normative_validator.py` / `answer_verification.py` | 441 / 436 / 394 | V4 = verificador LLM + capa determinista |
| Resto | 30 módulos | 7–420 | Ver `wc -l src/*.py` |

Flujo de una consulta larga en producción: traducción (LLM) → RRE (multi‑evento: ≤7 evidencias + 2 relacionados) → **análisis LLM** (enrutado analítico + reintento de contrato) → reparación de citas → **verificador V4 (LLM)** → DIG duro → UI. Hasta **3 llamadas LLM secuenciales** por consulta, cada una con su propio timeout.

---

## 2. Hallazgos

### CRÍTICO

**C1 — Presupuesto de salida insuficiente y compartido con el razonamiento.**
`src/llm_provider.py:114` (`maxOutputTokens: 4096`), `:225` (Groq `max_tokens: 4096`). No hay `thinkingConfig` en todo `src/`. Los modelos del enrutado analítico (`gemini-flash-latest`, `gemini-2.5-flash`, `gemini-3.5-flash`; `src/ada_assistant.py:200`) y el verificador (`gemini-flash-latest`, `src/answer_verification.py:40`) razonan, y en Gemini los tokens de razonamiento consumen el mismo `maxOutputTokens`. El propio código ya registra `thoughts_tokens` aparte (`llm_provider.py:142`). En multi‑evento el texto visible disponible queda muy por debajo de 4096.
*Causa raíz del truncado.*

**C2 — El orden del esquema deja al final los campos que exige el DIG.**
`src/llm_provider.py:42-56`: `extended_analysis` (prosa larga) va **antes** de `answerability`, `evidence_quotes` y `evidence_conflicts`. Al truncarse, se pierden justamente los campos de los que dependen DIG‑01/02/03 y V4. El JSON queda sin cerrar → `parse_answer` devuelve `None`.

**C3 — `finishReason` se captura pero nadie lo usa.**
`llm_provider.py:151` y `:257` lo guardan; `:447` lo copia a `meta["finish_reason"]`. Ningún módulo lo lee (`grep finish_reason` solo da `llm_provider.py`). Consecuencias:
- el reintento de contrato (`ada_assistant.py:305-311`) repite **el mismo prompt con el mismo límite** → trunca igual de forma determinista y duplica el coste y la latencia;
- una respuesta truncada (texto no vacío) se considera éxito: no activa el fallback (`llm_provider.py:443-453`);
- la abstención sale como `DIG-00_JSON` (`decision_integrity.py:567-569`, `answer_verification.py:267-270`) en lugar de un diagnóstico de truncado.

**C4 — Cascada de timeouts sin presupuesto global (~115 s).**
`ada_assistant.py:245-267`: en multi‑evento se prueban secuencialmente hasta 3‑4 modelos con `fallback_policy="manual"`, cada uno con `timeout=35` (`llm_provider.py:127`), luego el modelo base, luego Groq (`timeout=30`, `:237`), y después el reintento de contrato (`:306`) repite toda la cadena. A eso se suma el verificador V4 (`ada_assistant.py:1884-1885`, otros 35 s). No hay plazo total por consulta. 3×35 s + base ≈ 115 s encaja con lo observado (**hipótesis**: falta el registro de producción por llamada para confirmar qué tramo consumió cada segundo).

### ALTO

**A1 — Verificador V4 con el mismo techo: veredicto parcial → modo reducido → DIG completo.**
`answer_verification.py:315-323`: si el JSON del verificador no cubre **todas** las frases (lo normal cuando una respuesta larga trunca el veredicto), `verdict=None` y en `:384-387` decide el DIG completo (DIG‑05/06/07/09…), mucho más estricto. Las respuestas largas, que son las que más frases tienen, son las más propensas a falsas abstenciones.

**A2 — `sin_respuesta_respaldada` por poda en cascada del `summary`.**
`answer_verification.py:294-305` (capa 1c) retira frases con cifras que no están en los pasajes **con cita válida**; `:336-343` retira las frases que el verificador marca sin respaldo; si el `summary` queda vacío, `:369-370` abstiene. En Golden Score la cifra rectora (duración del tiempo reglamentario) suele estar en otro artículo distinto al citado → la capa 1c puede vaciar el `summary` aunque la respuesta sea correcta. **Hipótesis** a confirmar con `registro['verification']['removed']` de las consultas de producción.

**A3 — Reglas temáticas fijas en `rre_engine.py` (incumplen CLAUDE.md §4).**
`rre_engine.py:1240-1449`: boosts a `passage_id` y páginas concretos (`P174-S190`, `P152-S179`, `P166/167-S187`, `P190-S197/198`, `P188/189-S196`, `P193-S198`; páginas 178–185). Atenuaciones que afectan a las páginas en cuestión:
- `:1404-1405`: con términos de conducta (en la consulta EN: “insult”, “derogatory”, “spirit of judo”…), multiplica ×0,10 las págs. 137–151, **160, 161** (continuación/Mate) y 173, 175;
- `:1426-1427`: con términos de agarre (EN: “grip”, “blocking”, “bending position”…), multiplica ×0,20 las págs. 137–151;
- `:1357-1358`: con “head/neck”, ×0,70 las págs. 138, 149, 150.
Son interruptores por palabra clave sobre la consulta **traducida**: si la traducción de una consulta de ne‑waza incluye “grip” o una de conducta, las págs. vecinas se hunden. Existe el interruptor `RRE_TOPIC_BOOSTS=0` (`:1451`) para medir sin ellas.

**A4 — Premisa de páginas errónea para “revisión/CARE”.**
Diagnóstico local: las págs. **139–144 son “Article 4 Gestures”** en el corpus. El sistema CARE está en **Art. 13.5, págs. 164–165**, y en Art. 2, pág. 136 (más la pág. 97). El RRE local sí devolvió 165 y 136 para una consulta de revisión. La batería de 28 consultas debe corregir su página esperada antes de usarla como criterio.

### MEDIO

**M1 — Dos parsers de JSON con criterios opuestos.** `response_structurer.py:264-266` rescata JSON truncado por regex para mostrarlo; `decision_integrity.py:335-348` exige JSON completo (`re.search(r"\{.*\}")` + `json.loads`). Lo que la UI podría mostrar, el DIG lo rechaza. Es correcto que el DIG no relaje, pero falta un clasificador común que distinga “truncado” de “no JSON”.

**M2 — Mutación de estado compartido en el enrutado.** `ada_assistant.py:246-248` modifica `mgr.gemini_model` / `mgr.fallback_policy` del gestor compartido (restaurado en `finally`). Con sesiones Streamlit concurrentes sobre el mismo `llm_manager`, una consulta puede leer el modelo de otra.

**M3 — Prompt multi‑evento sin límite de salida por sección.** El contrato pide `extended_analysis` “paso a paso” sin tope por evento; con ≤7 evidencias (`ada_assistant.py:676`, `:1649-1655`) la salida crece de forma lineal con el número de eventos.

**M4 — Recuperación sensible a la traducción.** Con traducciones EN propias, el RRE local acierta 166–172 (caída lateral: 168/172/169; rotación parcial: 168/171/169/170) y 153 (rango 3). El fallo de producción depende de `search_query_en`, que genera el LLM y no está registrado en el informe de las 28 consultas. Las listas de anclaje (`rre_engine.py:1082-1109`) y las reglas de A3 comparan palabras **en español** contra `query`, que es el texto **inglés** traducido (`ada_assistant.py:689-695`) → la mitad de los disparadores nunca se activan, salvo cuando la traducción falla.

### BAJO

**B1 — UI:** no se encontró recorte del dictamen principal (sin `max-height`/`line-clamp` sobre la respuesta; los `overflow: hidden` de `app.py:813`, `:1855` y `:1962` son del acordeón lateral y del visor PDF). Recortes intencionados de **extractos**, no de la respuesta: `app.py:3037` (cita sidecar, 280 car.), `app.py:2650` (historial, 300), `response_structurer.py:779` (brief local, 320). El “truncado visual” reportado es el truncado del LLM (C1/C2), no CSS.
**B2 — Timeouts fijos en código** (`llm_provider.py:127`, `:237`), sin variable de entorno.

---

## 2bis. Línea base de `pytest` (main @ c04b916, claves de API vacías, sin `tests/funcional`)

**958 pasan, 27 fallan, 21 omitidos** (≈6 min). Fallos previos, ajenos a esta auditoría:
- 26 en `tests/test_voice_field_lookup.py`: `playwright` `Page.wait_for_function: Timeout 5000ms` (entorno de navegador local; no es lógica RAG).
- 1 en `tests/test_multi_event_decomposition.py:525` (`test_adaptive_model_routing_escalates_multi_event_and_keeps_simple_on_lite`): espera `gemini-2.5-flash` como primer modelo analítico, pero `ada_assistant.py:200` pone primero `gemini-flash-latest`. El test y el código discrepan. **Resuelto (2026-12-02):** el Product Owner confirma `gemini-flash-latest` como primero; se actualizó el test en la rama `fix/test-enrutado-analitico` → 959 pasan, 26 fallan (solo `test_voice_field_lookup.py`).

Criterio de cada fase: no añadir fallos a esta línea base.

## 2ter. Evidencia de producción (SSH de solo lectura autorizado, 2026-12-02)

- Producción corre `c04b916`, el mismo commit que `main` local. Contenedor `ijf-sor-assistant` activo.
- **Producción no guarda por consulta** la traducción EN, `llm_meta`, `finish_reason`, los tiempos por llamada ni el registro de verificación: `llm_meta` solo vive en el historial de la sesión de Streamlit. `docker logs` tiene 11 líneas, sin errores. La última observación de feedback es del 14‑11. **No es posible reconstruir esos datos para las 28 consultas.**
- Lo único persistido es `data/usage_metrics.json` → `recent_queries`, con tope de 30, todas del 2026‑12‑02, con el modelo que respondió y los tokens:
  - **30/30 respondidas por `gemini-flash-lite-latest`.** El modelo registrado es `successful_model` de la llamada de análisis, así que el enrutado analítico (`gemini-flash-latest` → `2.5-flash` → `3.5-flash` → `1.5-flash`) **no consiguió respuesta de ningún modelo superior en ninguna consulta**, incluidas las multi‑evento. Eso refuerza C4: los candidatos fallan o agotan el plazo antes de caer al modelo base. Qué error da cada candidato se sabrá con el registro de F1.
  - Tokens de salida cerca del tope de 4096: **3992** (04:56), 3467 (18:30, Golden Score), 3398 (19:00), 3200 (17:10). Entrada de hasta 21 793 tokens.
  - ~~`query_preview` guarda los acentos como `�`~~ **Corregido (verificado en los bytes del archivo):** el archivo está en UTF‑8 correcto (`¿Qué artículo…` = `c2 bf 51 75 c3 a9…`, 0 caracteres U+FFFD) y `usage_tracker._save` ya usa `ensure_ascii=False`. El `�` lo producía la consola de Windows al mostrar la salida. No hay nada que corregir; F1b añade un test que lo fija.
- **Consecuencia:** para confirmar C4 y A2 en producción hace falta **persistir** el diagnóstico de F1 (fase F1b propuesta: añadir `calls`, `truncated` y `verification.reasons` al registro de `usage_tracker`).

## 2quater. Estado de la implementación (sin commit)

| Fase | Rama | Cambios | `pytest -k "not test_voice_field_lookup"` |
|---|---|---|---|
| Test de enrutado | `fix/test-enrutado-analitico` | `tests/test_multi_event_decomposition.py` | 959 pasan (con voz) |
| **F1** | `fix/f1-diagnostico-truncado` | `src/llm_provider.py`: `is_truncated()`, `meta.calls` (proveedor, modelo, segundos, finish_reason, thoughts_tokens, error_type), `meta.truncated`. `src/ada_assistant.py`: llamadas de toda la cascada y del reintento, `finish_reason`/`truncated` en `json_contract` y en el uso del verificador, abstención con la causa explicada y `DIG-00_TRUNCADO` **además de** `DIG-00_JSON`. Test nuevo: `tests/test_llm_truncation_diagnostics.py`. | **973 pasan, 0 fallan** |
| **F2** | `fix/f2-presupuesto-esquema` | `src/llm_provider.py`: `LLM_MAX_OUTPUT_TOKENS`, `LLM_MAX_OUTPUT_TOKENS_GROQ`, `LLM_THINKING_BUDGET`, `LLM_TIMEOUT_GEMINI_SECS` y `LLM_TIMEOUT_GROQ_SECS`, con los valores anteriores por defecto. `propertyOrdering` del esquema: `evidence_quotes`, `answerability`, `citations`, `summary`… y `extended_analysis` al final. Test nuevo: `tests/test_llm_output_budget.py`. | **982 pasan, 0 fallan** |

Notas:
- Ningún control del DIG se relaja. DIG‑05 y DIG‑09 no se tocan.
- El único cambio de comportamiento con la configuración actual es el **orden de generación** del JSON (F2). El presupuesto sigue en 4096 hasta que se fije `LLM_MAX_OUTPUT_TOKENS` en el entorno.
- Reordenar el esquema por sí solo **no evita** `DIG-00`: un JSON cortado sigue siendo inválido. Es requisito de F3 (reintento compacto) y reduce lo que se pierde. La palanca inmediata es `LLM_MAX_OUTPUT_TOKENS`, por ejemplo 8192, que debe medirse en la corrida A/B solo con Gemini, con autorización aparte.
- Las ramas apuntan todas a `c04b916`. Sin commits, los cambios de F1 y F2 conviven en el árbol de trabajo. Hay copia del diff de F1 en el scratchpad de la sesión para poder hacer commits por fase.

## 2quinquies. Corrida A/B `LLM_MAX_OUTPUT_TOKENS` 4096 vs 8192 (solo Gemini, autorizada, 2026-12-02)

**Montaje:**
- Código final F1+F2+F1b+F3, con los interruptores de producción de `docker-compose.yml` y `ADA_VERIFICATION_V4=1`.
- Groq sin clave y política `manual`, así que **no hubo llamadas a Groq**.
- Plazo global 90 s (valor por defecto).
- Una ejecución por consulta y grupo, intercalando los grupos.
- Resultados completos: `data/eval/ab_max_tokens_2026_12_02/resultados.json`.

| Consulta | 4096: estado / s / salida / razonamiento / finish | 8192: estado / s / salida / razonamiento / finish |
|---|---|---|
| Q04 Golden Score | ✅ 16,7 / 1248 / 0 / STOP | ✅ 28,1 / 1509 / 0 / STOP |
| Q06 continuación ne‑waza | ❌ `sin_respuesta_respaldada` 18,9 / 829 / 0 / STOP | ✅ 13,0 / 785 / 0 / STOP |
| Q11 inmovilización (multi) | ✅ 63,2 / 2400 / 3645 / **MAX_TOKENS → reintento compacto → STOP** | ✅ 25,0 / 1382 / 981 / STOP |
| Q21 secuencia (multi) | ✅ 71,5 / 2736 / 2237 / **MAX_TOKENS → reintento → base** | ✅ 75,7 / 984 / 0 / STOP |
| Q23 shidos + ne‑waza (multi) | ✅ 41,3 / 2195 / 728 / STOP | ✅ 47,8 / 2346 / 1290 / STOP |
| Q24 dictamen completo (multi) | ❌ `sin_respuesta_respaldada` 78,3 / 616 / 0 / STOP | ✅ 66,9 / 1195 / 0 / STOP |
| **Total** | **4/6 válidas · 2 cortes · media 48,3 s · máx. 78,3 s** | **6/6 válidas · 0 cortes · media 42,8 s · máx. 75,7 s** |

**Conclusiones** (con n=1 por grupo y temperatura 0,1, son indicios, no una prueba estadística):
1. **El corte es real con 4096 y desaparece con 8192.** Los 2 cortes vinieron de `gemini-flash-latest`, que razona y consumió 3645 y 2237 tokens de razonamiento dentro del mismo tope (C1 confirmado). El reintento compacto de F3 rescató ambos: sin F3, habrían acabado en `DIG-00_JSON`.
2. **Las 2 abstenciones de 4096 (Q06, Q24) no se deben al presupuesto.** Ambas terminaron con `STOP`, muy por debajo del tope, y con el mismo modelo que en 8192. La abstención la produjo la poda del verificador V4, que dejó vacío el `summary` (A2). Es variación entre ejecuciones del generador y del verificador. Para diagnosticarlo hay que persistir el **motivo** de cada frase retirada; hoy solo se guarda el número.
3. **Cascada analítica, medida por primera vez:**
   - `gemini-2.5-flash` responde **NOT_FOUND** en 0,4 s: no está disponible para esta clave o API.
   - `gemini-flash-latest` agotó los **35 s** en 4 de 8 llamadas multi‑evento.
   - `gemini-3.5-flash` agotó el tiempo restante que le dejó el plazo, unos 19,6 s.
   - Con el plazo global de F3, el peor caso bajó a unos 58 s de LLM y 78 s en total (antes ~115 s). Los candidatos analíticos dejaron de encadenar tres esperas completas de 35 s.
4. **Fallo nuevo (N1):** un timeout de lectura HTTP se registra como `error_type="CONTENT"` (llamadas de 35,1 s y 19,6 s). En `GeminiClient.generate`, el `TimeoutError` que salta durante `response.read()` no es `URLError` y lo captura el `except Exception` genérico (`llm_provider.py`, rama "Fallo inesperado"). Debería clasificarse como `TEMPORARY`/`TIMEOUT`.

**Recomendación:**
- Fijar **`LLM_MAX_OUTPUT_TOKENS=8192`** en producción. Solo se pagan los tokens que se generan de verdad; en esta corrida la salida máxima fue de 2346.
- Revisar la lista `ANALYTICAL_GEMINI_CANDIDATES`: quitar `gemini-2.5-flash` y valorar un timeout propio, mayor, para `gemini-flash-latest`, o prescindir de la cascada.
- Corregir N1 y persistir los motivos de poda de V4 (F4).

## 2septies. F4 — verificador V4: presupuesto/plazo propios y trazabilidad de la poda (sin commit)

F4 se dividió en dos fases para respetar el máximo de 3 archivos de `src/` por misión.

**F4a** (`fix/f4a-verificador-presupuesto-timeout`; `src/llm_provider.py`, `src/ada_assistant.py`; test nuevo `tests/test_verifier_budget_and_timeouts.py`):
- **Presupuesto propio del verificador:**
  - `ADA_VERIFIER_MAX_OUTPUT_TOKENS`: **8192 por defecto**. Antes heredaba el tope global de 4096.
  - `ADA_VERIFIER_THINKING_BUDGET`: opcional.
  - `ADA_VERIFIER_TIMEOUT_SECS`: 35 s por llamada.
  - `ADA_VERIFIER_TOTAL_SECS`: 60 s en total.
- **Veredicto cortado:** si se corta (`MAX_TOKENS`), se reintenta **una vez** con el doble de presupuesto, siempre dentro del plazo total. Si sigue cortado, queda marcado como `truncated` y V4 pasa al modo REDUCIDA como hasta ahora: un veredicto parcial nunca se toma por verificación. El uso de tokens suma los dos intentos y queda registrado en `usage.attempts`.
- **N1 corregido:** un timeout de lectura ya no se clasifica como `CONTENT`. Ahora es `TEMPORARY` con `is_timeout=True`, igual que el timeout de conexión, que el test existente ya fijaba como `TEMPORARY`. Cada llamada del diagnóstico lleva `timeout: true`.
- `pytest -k "not test_voice_field_lookup"`: **1010 pasan, 0 fallan**.

**F4b** (`fix/f4b-trazabilidad-poda`; `src/answer_verification.py`, `src/usage_tracker.py`; test nuevo `tests/test_verification_prune_trace.py`):
- **Capa de cada frase retirada:** cada frase lleva `layer` (`1b` pasaje sin cita literal, `1c` cifra sin respaldo, `2` verificador). Si el resumen tenía contenido y quedó vacío (`sin_respuesta_respaldada`), se registra `summary_trace`: frases previas, capas que lo vaciaron y motivo de cada frase.
- **Persistencia en `usage_metrics.json`:** se guardan `removed_detail` (campo, capa y motivo, máximo 12, **nunca el texto de la frase**) y `summary_trace`.
- **Capa 1c, falsas cifras corregidas** (comprobado antes del cambio). Contaba como cifras afirmadas:
  - la edición del documento: `SOR 2026-08` → `8`; `edición 2026-08` → `2026`, `8`;
  - localizadores que `DIG06_REFS` no cubría: `párrafo 5`, `punto 3`, `inciso 4`, `numeral 3`, `subapartado`, `anexo`, `Apéndice D.2`;
  - cifras escritas con letra en la consulta: «dos shidos» (Q23) no servía de respaldo para «2 shidos».

  Ahora se reconocen las referencias (solo con `DIG06_REFS` activo, como la regla del DIG) y los cardinales 2–10 de la consulta (es/en; sin `uno/una/one` ni ordinales, que son ambiguos).
- **Sin relajar controles:** una cifra afirmada que no está en los pasajes citados ni en la consulta se sigue retirando (`4 minutos`, `3 shidos`, `-66 kg` sin respaldo: probado). `decision_integrity.py` (DIG‑06, DIG‑05, DIG‑09) **no se toca**. En modo REDUCIDA, el DIG completo sigue con su regla de referencias original.
- `pytest -k "not test_voice_field_lookup"`: **1028 pasan, 0 fallan**.

**Limitación:** no hay forma de reproducir las abstenciones de Q06 y Q24 de la A/B, porque entonces no se guardaba el motivo. A partir de F4b, `usage_metrics.json` dirá en producción qué capa y qué motivo vacían cada resumen.

## 2octies. F5 y F6 — reglas fijas del RRE y concurrencia del asistente (sin commit)

### F5 — reglas del RRE por artículo y concepto, no por página ni identificador (`fix/f5-limpieza-reglas-rre`)

Archivos: `src/rre_engine.py` y `src/normative_ontology.py`; test nuevo `tests/test_rre_structural_anchors.py`.

**Medición previa** (benchmark_v2 DEV, las 62 consultas DICT/LLM ya registradas en `data/eval/fase11/diag_retrieval_dev.json`):
- Sin LLM y sin abrir `test_sealed`. Se usa el mismo método que `scripts/eval_r1_channel_champions.py` (paquete entregado y equivalencia de textos idénticos) con un script del scratchpad. El script del repo no se ejecutó porque su `load_items` lee también el archivo sellado y sobrescribiría `data/eval/fix3/`.
- **Base `7cfae09`:** R@5 = **0.806** con las reglas y **0.790** con `RRE_TOPIC_BOOSTS=0`. Solo B2‑CAT‑003/DICT depende de las reglas (regla de cadetes, U18).
- **`pytest` con `RRE_TOPIC_BOOSTS=0`:** fallan 11 tests de reglas concretas: cabeza/puente, head‑diving, cadetes, osaekomi y ne‑waza fuera del área de seguridad, y color del judogi. Se usaron como barrera.

**Qué se penalizaba sin motivo.** El mapa página → artículo muestra que los rangos fijos castigaban artículos válidos:

| Páginas | Artículo real | Antes |
|---|---|---|
| 137 | Art. 3 (árbitros sin arbitrar) | ×0,10 (conducta) y ×0,20 (kumikata) |
| 151 | Art. 5 (zonas válidas) | ×0,10 (conducta) y ×0,20 (kumikata) |
| 160–161 | Art. 11 (Mate) | ×0,10 en consultas de conducta |
| 173 / 175 | Art. 17 (osaekomi) / Art. 18 | ×0,10 en consultas de conducta |
| 138–150 | Art. 4 (gestos) | este sí era el objetivo de la regla |

**Cambio:**
- **Anclas estructurales** en `normative_ontology.TOPIC_ANCHORS`. Cada regla apunta a un **artículo (o familia de apéndice) más un concepto del texto**. Por ejemplo, conducta → Art. 18.2.2 con «spirit of judo», que da exactamente P190‑S198 y P193‑S198, igual que antes pero sin escribir sus identificadores.
- `rre_engine` usa `_anchor_pids` / `_boost_anchor`:
  - las anclas se calculan una vez y quedan en caché;
  - si dos pasajes tienen el mismo texto por solapamiento de segmentación (P152‑S179 y P152‑S180), cuenta el primero del corpus.
- **Gestos:** la atenuación se decide por artículo o encabezado (Art. 4, «Gestures»), no por rango de páginas. Así se dejan de penalizar el Art. 3, el Art. 5, el Art. 11, el Art. 17 y el Art. 18.
- **Kumikata:**
  - el apéndice del judogi pasa de las pp. 115–127 a la familia `C1`;
  - el glosario y el historial pasan de las pp. 250–275 a `G1` y `H1`;
  - la afinidad fina por página (178, 179, 180, 183) pasa a conceptos del texto dentro del Art. 18.1.2: pistol/pocket/cross grip, under the belt, trouser, inside the sleeve/interlock.
- **Historial de versiones:** de las pp. 259–298 a la familia `H1` (mismo conjunto).
- **Sin pid ni página literal en el bloque.** Un test comprueba que el bloque de reglas de tema no contiene identificadores de pasaje ni comparaciones de página.
- `RRE_TOPIC_BOOSTS=0` sigue anulando el bloque, para medir.

**Resultado:**
- **R@5 DEV = 0.806** (sin pérdidas; B2‑CAT‑003 se mantiene). En 60 de 62 consultas el paquete es idéntico; en B2‑EXC‑005 (DICT y LLM) solo cambia el orden dentro del top‑5 y sigue acertando. Detalle en `data/eval/f5_reglas_rre_2026_12_02/resultados.json`.
- **Consulta de conducta** «insult to the opponent after mate in ne-waza outside the contest area»:
  - antes, el top‑8 no tenía ni el Art. 11 (P160/P161) ni el Art. 5 (P151);
  - ahora P160 y P161 conservan su puntuación (0,112, la misma que sin reglas) y P151 sube por la regla del área de combate;
  - los gestos siguen atenuados.
- Los 11 tests barrera pasan.
- `pytest -k "not test_voice_field_lookup"`: **1055 pasan, 0 fallan** (27 tests nuevos).

**Queda fuera de F5** (fuera del bloque pedido; se proponen para una fase posterior):
- `rre_engine.py` mantiene la regla de puntuación lateral (P168/P169 del Art. 15);
- y la tabla `f1_to_sec2` de plantillas F1.3, que responde a una página pedida explícitamente en la consulta.

### F6 — sin estado compartido en el enrutado del asistente (`fix/f6-concurrencia-ada`, sobre F5)

Archivos: `src/ada_assistant.py` y `src/llm_provider.py`. Test nuevo: `tests/test_ada_concurrency.py`. Se adaptan `tests/test_llm_compact_retry_deadline.py`, `tests/test_llm_truncation_diagnostics.py` y `tests/test_multi_event_decomposition.py`.

**Problema (M2), reproducido con el código anterior.** Una consulta simple lanzada mientras otra multi‑evento recorría la cascada analítica salió por **`gemini-flash-latest`** en lugar de `flash-lite`. Además heredó la política `manual`, es decir, sin Groq de respaldo. La causa es que el gestor compartido (caché de Streamlit) y el asistente se mutaban durante la cascada (`gemini_model`, `fallback_policy`, `_active_analytical_routing`, `_llm_deadline`). El plazo global podía además ponerse a `None` cuando terminaba otra consulta.

**Cambio:**
- **`generate_with_fallback(..., gemini_model=None, fallback_policy=None)`.** El modelo y la política valen solo para esa llamada. `_get_client` crea el cliente con ese modelo, y el gestor no cambia nunca.
- **`_invoke_with_adaptive_routing(..., analytical, deadline)`** recibe el enrutado y el plazo como parámetros. Los candidatos se llaman con `gemini_model=cand, fallback_policy="manual"`.
- **`_call_llm(prompt, analytical=None)`:** el plazo global es una variable local que pasa a `_call_analysis_llm`. El reintento compacto ya no conmuta un atributo: recibe `analytical=False` si la cascada ya había caído al modelo base.
- **`analyze_situation`** marca el enrutado multi‑evento en un `ContextVar`, que es propio de cada hilo o petición. `_call_llm` conserva su firma `(prompt)`, que usan los ~80 sustitutos de prueba.
- Se eliminan `_active_analytical_routing` y `_llm_deadline` de la instancia.

**Tests:**
- generar con modelo y política por llamada sin mutar el gestor;
- dos consultas multi‑evento retenidas dentro de la cascada mientras cuatro simples se resuelven en paralelo, cada una con su modelo;
- `ContextVar` aislado por hilo;
- cuatro análisis simultáneos, cada uno con su plazo.

Con el código anterior fallan los 4.

- `pytest -k "not test_voice_field_lookup"`: **1059 pasan, 0 fallan** (4 tests nuevos).
- **Sin cambio de comportamiento en una sola consulta:** mismos modelos, misma cascada, mismos plazos y mismo `meta`.

## 2sexies. Commits por fase (para ejecutar a mano en PowerShell)

Los commits de test, F1, F2, F1b, F3, F4a, F4b y docs ya están hechos en la rama `fix/f4b-trazabilidad-poda` (`7cfae09`). Quedan F5, F6, este informe y la integración en `main`.

Las versiones verificadas están en `.git/ijf-fases/<fase>/`, que git no versiona. Cada una es exactamente la que pasó `pytest` en su fase:

| Fase | Archivo | SHA‑256 |
|---|---|---|
| F5 | `rre_engine.py` / `normative_ontology.py` | `8814ddcc…` / `156e62a2…` |
| F6 | `ada_assistant.py` / `llm_provider.py` | `448affbf…` / `6d691a13…` |

Antes de empezar, el árbol tiene el estado final (F6). Las ramas `fix/f5-limpieza-reglas-rre` y `fix/f6-concurrencia-ada` apuntan a `7cfae09`, así que cambiar de rama no altera los archivos. Los archivos de F5 y de F6 no se solapan. Desde `C:\PROYECTOS\IJF-SOR-Assistant`, en este orden:

```powershell
# 1. F5 - reglas del RRE por articulo y concepto (sin pid ni pagina fija)
git switch fix/f5-limpieza-reglas-rre
Copy-Item .git/ijf-fases/F5/rre_engine.py, .git/ijf-fases/F5/normative_ontology.py src/ -Force
git add src/rre_engine.py src/normative_ontology.py tests/test_rre_structural_anchors.py data/eval/f5_reglas_rre_2026_12_02/resultados.json
git commit -m "refactor(rre): F5 replace fixed page/passage topic rules with structural article+concept anchors" -m "Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>"

# 2. F6 - modelo, politica, plazo y enrutado por llamada (sin estado compartido)
git branch -f fix/f6-concurrencia-ada HEAD
git switch fix/f6-concurrencia-ada
Copy-Item .git/ijf-fases/F6/ada_assistant.py, .git/ijf-fases/F6/llm_provider.py src/ -Force
git add src/ada_assistant.py src/llm_provider.py tests/test_ada_concurrency.py tests/test_llm_compact_retry_deadline.py tests/test_llm_truncation_diagnostics.py tests/test_multi_event_decomposition.py
git commit -m "fix(ada,llm): F6 per-call model, fallback policy, deadline and routing; no shared state mutation" -m "Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>"

# 3. Informe actualizado (F5/F6)
git add docs/audits/AUDITORIA_TRUNCADO_RRE_VERIFICADOR_2026-12-02.md
git commit -m "docs(audit): F5/F6 results and commit/merge commands" -m "Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>"

# 4. Comprobacion de la rama final (debe dar 0 fallos)
git status --short src tests
git log --oneline -12
python -m pytest tests -k "not test_voice_field_lookup" -q
```

Cada rama contiene la anterior: test → F1 → F2 → F1b → F3 → F4a → F4b (+ docs) → F5 → F6 (+ docs). `git status` mostrará todavía los archivos sin seguimiento que ya existían antes (`data/eval/*`, `experiments/*`, otras auditorías, `CLAUDE.local.md`). No forman parte de esta misión.

**Paso final: integrar en `main`.** Requiere la aprobación expresa del Product Owner, porque `main` es producción. Antes conviene la revisión del `git diff` por el auditor QA (§1 de CLAUDE.md).

```powershell
# 5. Revisar el diff completo contra main (QA)
git diff --stat main...fix/f6-concurrencia-ada

# 6. Integrar con un commit de merge (rama protegida: nunca commits directos en main)
git switch main
git pull --ff-only
git merge --no-ff fix/f6-concurrencia-ada -m "merge: F1-F6 truncation diagnostics, output budget, compact retry and deadline, V4 verifier, RRE structural anchors, ADA concurrency" -m "Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>"
python -m pytest tests -k "not test_voice_field_lookup" -q

# 7. Publicar main (solo con autorizacion; el despliegue en Oracle Cloud es un paso aparte)
git push origin main
```

Si `git pull --ff-only` trae cambios nuevos de `main`, se debe repetir `pytest` en la rama antes del merge.

**Activación en producción** (decisión del Product Owner; nada llega a producción sin despliegue autorizado):
- `LLM_MAX_OUTPUT_TOKENS=8192` en el entorno.
- Los valores por defecto de F3/F4 se aplican al desplegar el código: plazo de 90 s y verificador con 8192 tokens, 35 s por llamada y 60 s en total.
- F5 y F6 no necesitan variables nuevas.

## 3. Plan de refactorización (ramas `fix/*`, ≤3 archivos de `src/` por fase, `pytest tests` en cada una)

| Fase | Archivos | Cambio | Verificación |
|---|---|---|---|
| **F1 Diagnóstico** | `llm_provider.py`, `ada_assistant.py` | Propagar `finish_reason`; si `MAX_TOKENS`, marcar `meta["truncated"]=True`; código de abstención `DIG-00_TRUNCADO` distinto de `DIG-00_JSON` (sin relajar: sigue abstenido). Registro por llamada de `secs`, `model`, `thoughts_tokens`. | Test con mock de `finishReason=MAX_TOKENS` → abstención con el código nuevo; los tests DIG existentes no cambian. |
| **F2 Presupuesto de salida** | `llm_provider.py` | `maxOutputTokens` y `thinkingBudget` configurables por entorno (`LLM_MAX_OUTPUT_TOKENS`, `LLM_THINKING_BUDGET`); valores por defecto actuales para no cambiar comportamiento hasta autorizar. Reordenar el esquema: `answerability`, `evidence_quotes`, `citations` y `summary` **primero**; `extended_analysis` al final (`propertyOrdering`). | Test del payload generado (sin red). A/B solo con Gemini, con autorización aparte. |
| **F3 Reintento inteligente** | `ada_assistant.py` | Si el primer intento trunca, el reintento usa un contrato **compacto** (límite por campo, `extended_analysis` breve) en vez de repetir el prompt. Plazo global por consulta (p. ej. 60 s) que corta la cascada de modelos. | Tests con mocks: truncado → 2.º prompt distinto; plazo agotado → abstención controlada sin esperar más. |
| **F4 Verificador** | `answer_verification.py`, `ada_assistant.py` | Veredicto en lotes o con `n` + booleanos compactos; mismo control de `finish_reason`; trazar en `rec` por qué se vació el `summary`. Sin tocar DIG‑05/09. | Tests V4 existentes + caso de veredicto parcial por truncado. |
| **F5 Reglas fijas RRE** (hecho, §2octies) | `rre_engine.py`, `normative_ontology.py` | Medir antes con `RRE_TOPIC_BOOSTS=0` sobre benchmark dev (no `test_sealed`). Retirar las atenuaciones por rango de página (A3) y sustituirlas por señales genéricas (encabezado/artículo vía `normative_ontology`). | `scripts/eval_r1_channel_champions.py` y la batería de golden sin LLM; R@5 sin pérdidas. |
| **F6 Concurrencia** (hecho, §2octies) | `ada_assistant.py`, `llm_provider.py` | Pasar modelo y política por llamada en lugar de mutar `llm_manager`. | Test con dos hilos y mocks. |

Antes de F1: corregir las páginas esperadas de la batería de 28 consultas (A4) y extraer de producción, **con aprobación SSH**, `llm_meta` y `verification` de esas consultas para confirmar las hipótesis C4 y A2.
