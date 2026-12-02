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

## 2sexies. Commits por fase (para ejecutar a mano en PowerShell)

El permiso de la sesión bloqueó `git commit`. Las versiones de los archivos de `src/` que cambian en más de una fase están en `.git/ijf-fases/<fase>/`; git no versiona esa carpeta. Cada versión es exactamente la que pasó `pytest` en su fase.

| Fase | Archivo | SHA‑256 |
|---|---|---|
| F1 | `llm_provider.py` / `ada_assistant.py` | `6031fd03…` / `fe8b82ec…` |
| F2 | `llm_provider.py` (`ada_assistant.py` = F1) | `69850bbb…` |
| F1b | `usage_tracker.py` | `9184135a…` |
| F3 | `llm_provider.py` / `ada_assistant.py` | `350f1b30…` / `a37507d9…` |
| F4a | `llm_provider.py` / `ada_assistant.py` | `0d71fa06…` / `04b33002…` |
| F4b | `answer_verification.py` / `usage_tracker.py` | `5ab7581c…` / `319e5b12…` |

Antes de empezar, el árbol tiene el estado final (F4b). Todas las ramas apuntan a `c04b916`, así que cambiar de rama no altera los archivos. Desde `C:\PROYECTOS\IJF-SOR-Assistant`, en este orden:

```powershell
# 0. Test de enrutado (base de F1)
git switch fix/test-enrutado-analitico
git add tests/test_multi_event_decomposition.py
git commit -m "test(ada): align analytical routing test with gemini-flash-latest first" -m "Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>"

# 1. F1 - diagnostico de truncado
git branch -f fix/f1-diagnostico-truncado HEAD
git switch fix/f1-diagnostico-truncado
Copy-Item .git/ijf-fases/F1/llm_provider.py, .git/ijf-fases/F1/ada_assistant.py src/ -Force
git add src/llm_provider.py src/ada_assistant.py tests/test_llm_truncation_diagnostics.py
git commit -m "feat(llm,ada): F1 truncation diagnostics (finish_reason, per-call timing, DIG-00_TRUNCADO)" -m "Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>"

# 2. F2 - presupuesto de salida y orden del esquema
git branch -f fix/f2-presupuesto-esquema HEAD
git switch fix/f2-presupuesto-esquema
Copy-Item .git/ijf-fases/F2/llm_provider.py src/ -Force
git add src/llm_provider.py tests/test_llm_output_budget.py
git commit -m "feat(llm): F2 configurable output budget, thinking budget, timeouts and schema propertyOrdering" -m "Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>"

# 3. F1b - observabilidad en usage_metrics.json
git branch -f fix/f1b-observabilidad-usage HEAD
git switch fix/f1b-observabilidad-usage
Copy-Item .git/ijf-fases/F1b/usage_tracker.py src/ -Force
git add src/usage_tracker.py tests/test_usage_diagnostics.py
git commit -m "feat(usage): F1b persist per-query diagnostics in usage_metrics.json" -m "Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>"

# 4. F3 - reintento compacto y plazo global
git branch -f fix/f3-reintento-compacto-y-plazo-global HEAD
git switch fix/f3-reintento-compacto-y-plazo-global
Copy-Item .git/ijf-fases/F3/llm_provider.py, .git/ijf-fases/F3/ada_assistant.py src/ -Force
git add src/llm_provider.py src/ada_assistant.py tests/test_llm_compact_retry_deadline.py tests/test_llm_schema_rigor.py tests/test_dig_v3_fixes.py
git commit -m "feat(ada,llm): F3 compact retry on MAX_TOKENS and global analysis deadline" -m "Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>"

# 5. F4a - presupuesto y plazo propios del verificador V4 + timeouts (N1)
git branch -f fix/f4a-verificador-presupuesto-timeout HEAD
git switch fix/f4a-verificador-presupuesto-timeout
Copy-Item .git/ijf-fases/F4a/llm_provider.py, .git/ijf-fases/F4a/ada_assistant.py src/ -Force
git add src/llm_provider.py src/ada_assistant.py tests/test_verifier_budget_and_timeouts.py
git commit -m "feat(ada,llm): F4a V4 verifier own output budget and deadline; classify read timeouts as TEMPORARY" -m "Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>"

# 6. F4b - trazabilidad de la poda V4 y referencias normativas en la capa 1c
git branch -f fix/f4b-trazabilidad-poda HEAD
git switch fix/f4b-trazabilidad-poda
Copy-Item .git/ijf-fases/F4b/answer_verification.py, .git/ijf-fases/F4b/usage_tracker.py src/ -Force
git add src/answer_verification.py src/usage_tracker.py tests/test_verification_prune_trace.py
git commit -m "feat(verification,usage): F4b prune layer trace, summary_trace and normative locators in layer 1c" -m "Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>"

# 7. Informe y resultados A/B
git add docs/audits/AUDITORIA_TRUNCADO_RRE_VERIFICADOR_2026-12-02.md data/eval/ab_max_tokens_2026_12_02/resultados.json
git commit -m "docs(audit): truncation/RRE/verifier audit, production evidence and A/B 4096 vs 8192" -m "Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>"

# Comprobacion final: src/ y tests/ sin cambios pendientes
git status --short src tests
git log --oneline -9
```

Cada rama contiene la anterior: test → F1 → F2 → F1b → F3 → F4a → F4b (+ docs). `git status` no quedará vacío del todo porque siguen los archivos sin seguimiento que ya existían antes (`data/eval/*`, `experiments/*`, otras auditorías, `CLAUDE.local.md`); no forman parte de esta misión.

**Activación en producción** (decisión del Product Owner; ningún cambio llega a producción sin despliegue autorizado): `LLM_MAX_OUTPUT_TOKENS=8192` en el entorno. Los valores por defecto de F3/F4 (plazo de 90 s, verificador 8192/35 s/60 s) se aplican al desplegar el código.

## 3. Plan de refactorización (ramas `fix/*`, ≤3 archivos de `src/` por fase, `pytest tests` en cada una)

| Fase | Archivos | Cambio | Verificación |
|---|---|---|---|
| **F1 Diagnóstico** | `llm_provider.py`, `ada_assistant.py` | Propagar `finish_reason`; si `MAX_TOKENS`, marcar `meta["truncated"]=True`; código de abstención `DIG-00_TRUNCADO` distinto de `DIG-00_JSON` (sin relajar: sigue abstenido). Registro por llamada de `secs`, `model`, `thoughts_tokens`. | Test con mock de `finishReason=MAX_TOKENS` → abstención con el código nuevo; los tests DIG existentes no cambian. |
| **F2 Presupuesto de salida** | `llm_provider.py` | `maxOutputTokens` y `thinkingBudget` configurables por entorno (`LLM_MAX_OUTPUT_TOKENS`, `LLM_THINKING_BUDGET`); valores por defecto actuales para no cambiar comportamiento hasta autorizar. Reordenar el esquema: `answerability`, `evidence_quotes`, `citations` y `summary` **primero**; `extended_analysis` al final (`propertyOrdering`). | Test del payload generado (sin red). A/B solo con Gemini, con autorización aparte. |
| **F3 Reintento inteligente** | `ada_assistant.py` | Si el primer intento trunca, el reintento usa un contrato **compacto** (límite por campo, `extended_analysis` breve) en vez de repetir el prompt. Plazo global por consulta (p. ej. 60 s) que corta la cascada de modelos. | Tests con mocks: truncado → 2.º prompt distinto; plazo agotado → abstención controlada sin esperar más. |
| **F4 Verificador** | `answer_verification.py`, `ada_assistant.py` | Veredicto en lotes o con `n` + booleanos compactos; mismo control de `finish_reason`; trazar en `rec` por qué se vació el `summary`. Sin tocar DIG‑05/09. | Tests V4 existentes + caso de veredicto parcial por truncado. |
| **F5 Reglas fijas RRE** | `rre_engine.py` | Medir antes con `RRE_TOPIC_BOOSTS=0` sobre benchmark dev (no `test_sealed`). Retirar las atenuaciones por rango de página (A3) y sustituirlas por señales genéricas (encabezado/artículo vía `normative_ontology`). | `scripts/eval_r1_channel_champions.py` y la batería de golden sin LLM; R@5 sin pérdidas. |
| **F6 Concurrencia** | `ada_assistant.py` | Pasar modelo y política por llamada en lugar de mutar `llm_manager`. | Test con dos hilos y mocks. |

Antes de F1: corregir las páginas esperadas de la batería de 28 consultas (A4) y extraer de producción, **con aprobación SSH**, `llm_meta` y `verification` de esas consultas para confirmar las hipótesis C4 y A2.
