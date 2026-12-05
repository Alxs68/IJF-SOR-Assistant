# Auditoría QA de cierre: `refactor/m0-limpieza-ab` → `main`

- **Fecha:** 2026-12-05.
- **Rama:** `refactor/m0-limpieza-ab`. Base de esta corrida: `5e9e0d7` más el registro de M9 en el BACKLOG.
- **Antecedentes:** `AUDITORIA_QA_SEGUNDA_2026-12-05.md`.

## 1. Dictamen

> **Actualización (segunda corrida, sección 7):** con plazos de 75 s (síntesis) y 60 s (verificador) y `GEMINI_THINKING_BUDGET=1024`, **K3, N1 y N2 pasan** (COMPLETA, unos 22 s cada una). **K1–K5 y las 2 inéditas responden con DIG sin fallos.** El merge queda pendiente solo de la **validación normativa del Product Owner** (sección 7) y de su aprobación expresa.

**Dictamen de la primera corrida: NO LISTO PARA EL MERGE.**

- K1, K2, K4 y K5 responden y pasan el control de integridad.
- K3 y las 2 consultas inéditas terminan en abstención por **tiempo de espera de Gemini (nivel gratuito)**: no se llegó a evaluar la calidad de esas respuestas.
- No hubo ninguna respuesta inventada: las abstenciones son limpias y explícitas.
- **Bloqueo:** latencia y configuración de los plazos (H6), no la arquitectura.

## 2. Configuración de la corrida en vivo

- **Arnés:** brazo B, con `ADA_QUERY_DECOMPOSITION=1`, `LLM_MAX_OUTPUT_TOKENS=8192`, `LLM_TIMEOUT_GEMINI_SECS=60`, `ADA_VERIFICATION_V4=1`, 5 s de pausa entre consultas y una sola ejecución por consulta.
- **Clave de Gemini:** la recargada, sobre el nivel `gemini_free`.
- **Groq:** desactivado en el arnés.
- **`GEMINI_API_KEY_PAID`:** no hay.
- **No se repiten:** K1 y K5, ya aprobadas.
- **Datos crudos:** `data/eval/m0_limpieza_2026_12_04/live_cierre_k2_k3_k4_n1_n2.json`.
- **Consultas inéditas:** redactadas para esta corrida. Ninguna de sus palabras clave («barrido», «sujeción», «pernera», «a medias») aparece en `dev.jsonl` ni en `tests/`. No se abrió `test_sealed`.
  - **N1 (puntuación y continuidad en el suelo):** barrido; uke cae sobre el hombro y la espalda a medias; tori lo sujeta 12 s en el suelo. Pregunta por la puntuación, si suma la sujeción y si hay mate entre ambas acciones.
  - **N2 (prohibición y sanción):** agarre del pantalón metiendo la mano dentro de la pernera. Pregunta si está permitido, qué sanción corresponde y qué pasa si se repite.

## 3. Resultados K1–K5 y consultas inéditas

| ID | Estado | Tipo | Tiempo | Tokens | Detalle |
|---|---|---|---|---|---|
| K1 | **SUCCESS** | COMPLETA | 88 s | 32.689 | Corrida previa del 2026-12-05 (`live_k1_k5_recarga_4096.json`). Yuko; continuar en ne-waza solo si es inmediato; si no, mate |
| K2 | **SUCCESS** | COMPLETA | 82 s | 23.268 | 4 subconsultas respaldadas. V4 retiró 1 frase de `extended_analysis` (waza-ari e ippon no están en el pasaje) |
| K3 | ABSTAIN | — | 59 s | 12.208 | El verificador V4 agotó **35 s** (`ADA_VERIFIER_TIMEOUT_SECS`, que no se subió). Con V4 en modo REDUCIDA, el DIG completo se abstiene (DIG-05, 06, 07 y 09) |
| K4 | **SUCCESS** | COMPLETA | 41 s | 18.049 | Toketa si uke controla la pierna de tori con sus piernas (P173); ippon con 20 s (P152, P167). La capa 1c retiró una frase con cifra sin respaldo |
| K5 | **SUCCESS** | COMPLETA | 56 s | 22.085 | Corrida previa (`live_k5_8192_60s.json`). Prohibido; shido o hansoku-make según el riesgo; mate; la proyección no puntúa |
| N1 | ABSTAIN | — | 62 s | 1.143 | La síntesis agotó **60 s** (`gemini-flash-latest`, nivel gratuito). Sin Groq ni nivel de pago, el fallback local abstiene. Recuperó yuko, mate y osaekomi (P166, P169, P160, P173) |
| N2 | ABSTAIN | — | 63 s | 1.242 | Igual que N1. Recuperó las faltas de agarre del Art. 18 (P180, P182, P187) |

**Para validar por el Product Owner (K2):**
- La respuesta dice que **no hay shido** si la salida forma parte de una técnica continua iniciada dentro (Art. 5, P151). Si no hay acción técnica, remite al Art. 18 (P149).
- El texto del Art. 18.1.1-5 sanciona salir intencionadamente **«without there being an attack engaged in a valid position»**. Con una técnica en curso, la ausencia de shido es coherente con ese texto.
- El artículo concreto (P177) **no se recuperó** (M6 abierto, M9 en el BACKLOG). La respuesta solo puede remitir al Art. 18 en general.

**H5 en vivo:** en ninguna de las 3 respuestas hubo conectores colgantes ni nota de alcance, porque las tres fueron COMPLETA. El mecanismo solo está probado con tests deterministas.

## 4. Estado de los hallazgos H1–H6

| Hallazgo | Estado |
|---|---|
| H1 Documentos complementarios | Fuera de este merge por decisión del Product Owner (deuda previa de `main`) |
| H2 / M6 Salida del área | **Parcial.** El léxico resuelve «empujado» y «to avoid an attack». K2 Q1 y 3 paráfrasis siguen abiertas (`xfail`) y pasan a **M9**, después del merge. `RRE_UNIT_RETRIEVAL=1` no lo resuelve y rompe 5 tests: queda apagado |
| H3 Pruebas | **Cerrado.** pytest completo: 1217 pasan, 0 fallan, 21 omitidas (19 solo en Linux y 2 sondas SHADOW), 5 `xfail` |
| H4 Enrutador | Cerrado con dobles. En vivo, la degradación sin proveedores da abstención limpia (K3, N1 y N2). Las transiciones reales a Groq y al nivel de pago siguen sin verificar |
| H5 Coherencia | **Cerrado** en código y tests. Sin ocasión de activarse en vivo |
| H6 Rendimiento | **CONFIRMADO en vivo.** 3 de 5 consultas de esta corrida se abstienen por plazo: síntesis de más de 60 s y verificador de más de 35 s, con `gemini-flash-latest` en el nivel gratuito |

**Recuperación:** R@5 DEV = **0.806**, igual que antes de M6 y sin cambios por consulta. Con `RRE_UNIT_RETRIEVAL=1` sería 0.823; queda apagado.

## 5. Qué falta para el merge (decisión del Product Owner)

1. **Plazos del verificador:** `ADA_VERIFIER_TIMEOUT_SECS=60` (hoy 35) y quizá `ADA_VERIFIER_TOTAL_SECS`. Es solo configuración en `docker-compose.yml`, igual que `LLM_TIMEOUT_GEMINI_SECS`.
2. **Latencia del nivel gratuito:** la síntesis de N1 y N2 superó 60 s. Opciones:
   - activar el nivel de pago (`GEMINI_API_KEY_PAID`) como respaldo;
   - un modelo de síntesis más rápido (`LLM_MODEL_SYNTHESIS`);
   - limitar el razonamiento (`LLM_THINKING_BUDGET`).
3. **Repetir solo K3, N1 y N2** con la configuración elegida.
4. **Validación normativa del Product Owner** de K2 y K4.

## 6. Coste de esta corrida

- 5 consultas, unos 56.000 tokens en total.
- 3 llamadas de síntesis completas (K2, K3 y K4), 2 verificaciones completas (K2 y K4) y 1 verificación agotada (K3).
- 2 síntesis agotadas (N1 y N2) sin respuesta.


## 7. Segunda corrida: K3, N1 y N2 con plazos y razonamiento acotado (2026-12-05)

**Cambios previos (configuración y un archivo de código):**
- `docker-compose.yml`:
  - `LLM_TIMEOUT_GEMINI_SECS`: de 60 a **75**;
  - `ADA_VERIFIER_TIMEOUT_SECS`: **60** (antes, 35 por defecto);
  - `GEMINI_THINKING_BUDGET`: **1024** por defecto.
- `src/llm_provider.py`, nueva `gemini_thinking_budget()`:
  - fija `thinkingConfig.thinkingBudget` solo en la síntesis (M3) y la verificación (V4), solo en Gemini;
  - no lo aplica a la descomposición (M1) ni a Groq;
  - un presupuesto explícito (`ADA_VERIFIER_THINKING_BUDGET`) tiene prioridad;
  - un valor negativo deja decidir al modelo.
- **Tests:** 4 nuevos en `tests/test_llm_tier_router.py`; 1 adaptado en `tests/test_verifier_budget_and_timeouts.py`, porque ahora el verificador recibe 1024.

**Corrida:** solo K3, N1 y N2, con 5 s de pausa. Exportadas `ADA_VERIFIER_TIMEOUT_SECS=60`, `LLM_TIMEOUT_GEMINI_SECS=75`, `LLM_MAX_OUTPUT_TOKENS=8192` y `GEMINI_THINKING_BUDGET=1024`. Datos: `data/eval/m0_limpieza_2026_12_04/live_cierre2_k3_n1_n2_thinking1024.json`.

| ID | Estado | Tiempo | Síntesis / verificador | Tokens (análisis / V4) | DIG | Respuesta |
|---|---|---|---|---|---|---|
| K3 | **SUCCESS**, COMPLETA | 23 s | 13 s / 7 s | 17.552 (11.191 / 5.339) | sin fallos | Al entrenador: advertencia y, si reincide, fuera del área de competición el resto del día (P089). No afecta al resultado del atleta |
| N1 | **SUCCESS**, COMPLETA | 21 s | 14 s / 5 s | 17.325 (11.021 / 5.159) | sin fallos | Proyección: waza-ari o yuko según el ángulo (P169). Sujeción de 12 s: waza-ari. Sin mate entre las acciones por la continuidad (P166, P160) |
| N2 | **SUCCESS**, COMPLETA | 24 s | 17 s / 5 s | 19.835 (10.924 / 7.599) | sin fallos | Prohibido en tachi-waza: shido (Art. 18.1.2-13, P180; código PS13, P254). Mate y gesto. La segunda vez, otro shido |

La latencia de la síntesis bajó de más de 60 s (agotada) a 13–17 s, y la del verificador de más de 35 s (agotada) a 5–7 s.

**Para validar por el Product Owner (posibles fallos de contenido):**
1. **N1, incompleta:** si la proyección es waza-ari y la sujeción de 12 s también, son dos waza-ari, que dan **waza-ari-awasete-ippon** (Art. 16, P172) y el combate termina. La respuesta dice que la sujeción «suma una puntuación independiente de waza-ari» y no menciona el ippon. P172 no estaba entre los pasajes entregados.
2. **N1:** el criterio de waza-ari por «más de 90 grados del eje del hombro» debe contrastarse con el Art. 15. El pasaje P169 dice que la caída de lado (90 grados) o más hacia delante es yuko.
3. **K3, defecto de forma:** quedan restos de puntuación (`,,.` al final del resumen; «regido por y.» en Q3) tras una cita retirada. No los causó V4 (0 frases retiradas), así que la limpieza de H5 no actuó. Vienen de otra etapa de reparación de citas.
4. **Razonamiento:** con 1024 el modelo informa de 0 tokens de razonamiento. Hay que vigilar si eso empobrece respuestas como N1.

## 8. Estado final para el merge

- **pytest completo, tras el cambio de `GEMINI_THINKING_BUDGET`:** 1222 pasan, 0 fallan, 21 omitidas, 5 `xfail` (M6/M9).
- **R@5 DEV:** 0.806 (sin cambios en la recuperación).
- **En vivo:** K1, K2, K3, K4, K5, N1 y N2 dan SUCCESS con DIG sin fallos.
- **Pendiente:**
  - validación normativa del Product Owner (N1 en especial);
  - aprobación expresa del merge;
  - revisión del `git diff` por QA;
  - `.env.example`: añadir `GEMINI_THINKING_BUDGET` y `ADA_VERIFIER_TIMEOUT_SECS` (archivo protegido para Claude, a mano).
- **Después del merge:** M9 (segmentación del Art. 18.1.x), limpieza de restos de puntuación tras reparar citas (K3) y H6 con carga real.
