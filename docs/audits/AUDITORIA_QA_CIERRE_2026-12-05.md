# Auditoría QA de cierre: `refactor/m0-limpieza-ab` → `main`

- **Fecha:** 2026-12-05.
- **Rama:** `refactor/m0-limpieza-ab`. Base de esta corrida: `5e9e0d7` más el registro de M9 en el BACKLOG.
- **Antecedentes:** `AUDITORIA_QA_SEGUNDA_2026-12-05.md`.

## 1. Dictamen

**NO LISTO PARA EL MERGE.**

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
