# Segunda auditoría QA, previa al merge: `refactor/m0-limpieza-ab` → `main`

- **Commit auditado:** `094b4569e82d5be893787a127a4aef2b2126d5f7`
- **Fecha:** 2026-12-05
- **Restricciones:** sin cambios de código, sin commits, sin merge y sin llamadas reales a Gemini ni Groq.
- **Entorno:** Windows 10, Python 3.12.10, pytest 8.3.3, máquina de desarrollo local (no un entorno limpio).

## Dictamen

**Se mantiene el bloqueo del merge.** Clasificación de cada hallazgo:

| Hallazgo | Resultado | Origen |
|---|---|---|
| H1 Cobertura documental complementaria | **CONFIRMADO** | Ya existía en `main`; no lo introduce la rama |
| H2 Shido por salir del área (M6) | **CONFIRMADO** | Recuperación; abierto desde la A/B de M0 |
| H3 Pruebas automatizadas | **DESCARTADO** (reproducido) | — |
| H4 Enrutamiento de proveedores | **DESCARTADO** con dobles; transiciones reales **NO VERIFICABLES** | — |
| H5 Coherencia de síntesis y verificación | **PARCIALMENTE CONFIRMADO** | Diseño |
| H6 Rendimiento y concurrencia | **NO VERIFICABLE** sin carga real; cota teórica preocupante | Diseño y configuración |

## H1. Cobertura documental complementaria: CONFIRMADO

**Evidencia:**
- El corpus activo (`src/corpus_config.py` → `data/processed/rebuild_2026_08_corrected/passages_candidate.json`) tiene **385 pasajes, todos de un único origen**: `SOR-2026-08-14-ENG`.
- El corpus complementario (`data/corpus_multisource/`) tiene 18 fragmentos de 6 documentos:
  - KUN-PPT-002, seminario de arbitraje;
  - KUN-NEW-001 y KUN-NEW-003, comunicados;
  - KUN-DIS-001, Código Disciplinario;
  - KUN-ETH-001, Código de Ética;
  - KUN-QSY-001, clasificación LA28.
- Solo se consulta con `RRE_ENABLE_SHADOW_MODE_MULTISOURCE=1`:
  - `src/rre_engine.py:365-367` y `:438-459`: `retrieve_supplementary` devuelve `[]` si el interruptor está apagado;
  - `:461+`: el modo sombra está aislado de la respuesta y solo escribe un registro.
- El interruptor **no figura en `docker-compose.yml`**. En producción ningún documento complementario llega a la respuesta.
- `docs/registro_documental_multifuente_ijf.csv` registra 31 documentos:
  - 1 APROBADO (el SOR);
  - 12 APROBADO_CONDICIONADO;
  - 15 PENDIENTE (portal de reglas PAG-001 a PAG-005 y vídeos de arbitraje VID-001 a VID-005, que son los que aclaran situaciones de arbitraje);
  - 2 ARCHIVADO;
  - 1 RECHAZADO.

**Conclusión:**
- Hoy el sistema **no puede** responder con aclaraciones que no estén en el PDF del SOR.
- La rama no cambia nada en esto.
- Incorporar las fuentes requiere que el Product Owner decida qué documentos se aprueban, y una misión propia de ingesta y recuperación.
- Si eso bloquea o no este merge es una decisión del Product Owner.

## H2. Shido por salir del área (M6): CONFIRMADO

**Reproducción:**
- Script: `qa_m6_retrieval.py`, en el scratchpad de la sesión.
- Usa el RRE local con los interruptores de producción y sin LLM.
- Las traducciones al inglés están escritas a mano, para no depender del modelo.

**Pasaje correcto:**
- `SOR-2026-08-P177-S193`, Art. 18.1.1 punto 5: shido por salir intencionadamente del área en tachi-waza o ne-waza sin un ataque en posición válida.
- Relacionados: `P151-S178` (Art. 5, la acción que empieza dentro) y `P160-S184` (Art. 11, mate cuando ambos salen).

| Consulta (EN) | ¿Recupera P177-S193 en el top 5? |
|---|---|
| K2 global: «steps out … without being forced … what penalty …» | **No** (sí P151) |
| «penalty … for intentionally going outside the contest area» | Sí (puesto 2) |
| «forces the opponent outside the contest area» | **No** |
| Nueva: «shido when both athletes step out … during a grip fight» | **No** (devuelve pasajes de kumikata del Art. 18) |
| Nueva: «leaves the competition area to avoid an attack» | Sí (puesto 1) |
| K2 por subconsultas (multi-evento, Q1 sanción y Q2 puntuación) | **No** (Q1 obtiene P151, P149 y P096) |

**Conclusión:**
- El pasaje solo se recupera cuando la consulta usa el vocabulario del SOR («intentionally», «to avoid»).
- No se recupera con paráfrasis («without being forced», «step out», «grip fight»).
- Es una brecha léxica y semántica de la recuperación, no del generador.
- La corrección debe ser estructural (equivalencias en `src/domain_lexicon.py` u ontología), sin reglas por pasaje.

**Nota normativa:**
- El SOR sanciona la salida **intencionada** (18.1.1-5). La salida forzada por el rival no está en esa lista.
- Al buscar en el corpus «forc\* opponent» solo aparece P178 (kumikata), no una sanción por empujar fuera.
- Conviene que el Product Owner confirme el criterio para la «salida forzada».

## H3. Pruebas automatizadas: DESCARTADO (reproducido)

**Comando:**
```
python -m pytest tests -q -rs -p no:cacheprovider --basetemp=<scratchpad>/pt_tmp2
```

**Resultado:** `1186 passed, 21 skipped, 8 warnings in 328.73s`, exit 0. **0 fallos.**

- Esta vez **sin excluir** `test_voice_field_lookup`: las cifras anteriores (1160 pasan, 26 deseleccionadas) la excluían, y ahora pasa.
- 19 de las 21 omisiones necesitan bash de Linux: `test_install_exp_rollback.py` (10) y `test_rotar_claves_servidor.py` (9), scripts de despliegue.
- Las otras 2 son sondas SHADOW condicionales (`test_shadow_units.py` y `test_adversarial_integrity_ada.py`): se omiten si la consulta no recibe contexto SHADOW.
- No hay tests deshabilitados sin motivo.

**Cobertura de la rama:**
- `test_llm_tier_router.py` (10), `test_multi_event_budget.py` (18), `test_sub_answers_verification.py` (20) y `test_ada_concurrency.py` (4), entre otros.
- **M6 no tiene tests porque no está implementado.**

**Límite:** no es un entorno limpio (venv nuevo en Linux/ARM). Lo reproducible es el comando y el commit.

## H4. Enrutamiento de proveedores: DESCARTADO con dobles; NO VERIFICABLE en real

**Comprobado:**
- Con 10 tests sin red (`tests/test_llm_tier_router.py`):
  - paso de 1 a 2 por 429, 503 y tiempo agotado;
  - la guardia de tokens salta Groq sin llamarlo;
  - el nivel 3 recibe el prompt compactado;
  - sin clave de pago se degrada limpio al fallback local;
  - con política manual no hay transición;
  - el nivel queda registrado en `usage_metrics.json`.
- **En vivo** (K5, corrida 2 del 2026-12-05): tras el tiempo agotado de Gemini, sin Groq ni clave de pago, el resultado fue **ABSTAIN con el texto «Sin modelo generativo disponible…»**. No se presentó una respuesta simulada como normativa.

**Observaciones de diseño:**
- **Sin comprobación previa de cuota:** el router no comprueba la cuota antes de llamar. Intenta y pasa de nivel ante el error (429, 503, tiempo agotado, 402 o autenticación). Equivale a lo especificado, pero no es una comprobación previa.
- **Respuesta truncada o JSON inválido:** **no cambia de nivel**. Lo gestiona ADA: reintento compacto (F3) y, si falla, DIG-00 → abstención. Así ocurrió en K5, corrida 1. Es un diseño conservador, pero conviene que el Product Owner lo sepa.

**NO VERIFICABLE:** transiciones reales a Groq y a Gemini de pago. El arnés de las pruebas en vivo desactiva Groq, no hay `GEMINI_API_KEY_PAID`, y esta auditoría no está autorizada a hacer llamadas reales.

## H5. Coherencia de síntesis y verificación: PARCIALMENTE CONFIRMADO

**Existe (`src/answer_verification.py`):**
- Cada `sub_answers[i]` pasa por las mismas capas de verificación que el resumen (1b, 1c y 2).
- M5 (`_finalize_sub_answers`, `:319-363`): si una subconsulta se queda sin frases, pero el resumen verificado la respalda con un pasaje de esa subconsulta, toma esas frases. Así el desglose nunca es más estricto que el resumen.
- Si el resumen queda vacío, se reconstruye con las subrespuestas respaldadas (`:509-513`).
- Un SIN_RESPALDO no anula el resto: `response_kind` pasa a PARCIAL, no a abstención (`:514-519`).

**Falta:** ningún control **cruzado** comprueba que el veredicto del resumen no contradiga el de una subrespuesta (por ejemplo, el resumen dice «puntúa» y la subrespuesta dice NO). Cada frase se verifica contra los pasajes por separado; si ambas parecen respaldadas, la contradicción pasa.

**Evidencia en vivo:**
- **K2:** la incoherencia desapareció en la re-verificación, pero **M5 no llegó a activarse en vivo**; solo lo prueban 5 tests deterministas.
- **K1 y K5 (2026-12-05):** revisión manual sin contradicciones.
- **K1, defecto menor:** V4 retiró la primera frase del resumen y el resumen quedó empezando por «A continuación, …», una frase colgante.

## H6. Rendimiento y concurrencia: NO VERIFICABLE (con riesgo identificado)

**Observado (una sola ejecución cada uno):**
- K1: 88 s, 32.689 tokens.
- K5: 56 s, 22.085 tokens.

**Cota teórica con la configuración del commit:**
- Descomposición: hasta 60 s.
- Análisis: plazo de 90 s por consulta (`LLM_QUERY_BUDGET_SECS`).
- Verificador V4: hasta 60 s en total (`ADA_VERIFIER_TOTAL_SECS`).
- Peor caso: **más de 3 minutos** por consulta.

**Concurrencia:**
- Solo está probada con dobles: `test_ada_concurrency.py` (ContextVar por hilo) y el RRE con 3 hilos por consulta (`RRE_MULTI_EVENT_WORKERS`).
- No hay prueba de carga con consultas simultáneas reales ni medición de RAM frente al límite de 2,5 GB de OCI.

**No verificable sin autorización:** latencia por tipo de consulta (sencilla, intermedia, compleja) y consumo por proveedor. Requiere una batería en vivo autorizada.

## Criterios de merge (sección 7 del dictamen QA)

| Criterio | Estado |
|---|---|
| Cobertura de fuentes oficiales y complementarias | No cumplido (H1, decisión del Product Owner) |
| M6 resuelto y validado | No cumplido (H2) |
| Suite reproducible | Cumplido (H3) |
| Enrutamiento correcto | Cumplido con dobles; en real, parcial (H4) |
| Sin contradicciones entre subrespuestas y resumen | Parcial (H5) |
| K1–K5 superan de nuevo sus pruebas | K1 y K5 sí (2026-12-05); **K2, K3 y K4 no se repitieron** |
| Consultas nuevas no vistas | No evaluado; 2 de 3 consultas nuevas de recuperación fallan en H2 |

## Siguientes pasos propuestos (no ejecutados)

1. **M6 (estructural):** equivalencias de salida del área en `domain_lexicon.py`, con test de recuperación sobre paráfrasis no vistas.
2. **H5:** control cruzado entre el veredicto del resumen y los veredictos de las subconsultas.
3. **Batería en vivo autorizada:** K1–K5 más 5 consultas nuevas, con latencia y tokens por nivel.
4. **H1:** decisión del Product Owner sobre la aprobación de PAG y VID, y misión de ingesta.

## Anexo: acciones tras el dictamen (2026-12-05)

- **H1:** el Product Owner lo excluye de este merge; es deuda previa de `main`, con revisión editorial aparte.
- **H2 / M6, parcial:** equivalencias en `src/domain_lexicon.py`.
  - Recuperan el Art. 18.1.1-5: «empujado» (ES) y «to avoid an attack».
  - **Siguen fallando** (`xfail` en `tests/test_area_exit_retrieval.py`): K2 (global y por subconsultas), «pushed out», «forces the opponent outside» y «both step out … grip fight».
  - La equivalencia «penalty → shido» resolvía K2, pero se retiró por el invariante de no adelantar la sanción.
  - R@5 DEV: 0.806, sin cambios.
- **H5:** en `src/answer_verification.py`, limpieza de conectores colgantes, coherencia del resumen con los veredictos NO/SIN_RESPALDO y nota de alcance en las respuestas parciales.
