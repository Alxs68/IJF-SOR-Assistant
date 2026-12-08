# Informe M11h: tipicidad de las sanciones y vigencia del SOR 2026-08

- **Fecha:** 2026-12-08
- **Rama:** `fix/m11h-tipicidad-sanciones`, creada desde `main` (`679780c`). **Sin commit:** espera la autorización del Product Owner.
- **Constructor:** Claude Code
- **Destinatarios:** Gemini (arquitecto jefe) y el auditor QA
- **Llamadas reales a API:** 0. Todo se hizo offline.

## 1. Problema que reportó el Product Owner

En las consultas sobre el uso de la cabeza, el asistente responde con demasiada dureza: descalifica (hansoku-make) a quien usa la cabeza **sin clavarse**.

Criterio del Product Owner:
- clavarse en el tatami (*head diving*) se sanciona con hansoku-make en **cualquier categoría**;
- usar la cabeza para lanzar o para defenderse de un lanzamiento se sanciona con shido **solo en cadetes**;
- en junior y senior, usar la cabeza sin clavarse está permitido. El SOR no lo dice expresamente; lo aclara un documento complementario que pesa poco frente a las demás evidencias.

Directriz añadida por el Product Owner:
- el único SOR vigente es el de agosto de 2026;
- los documentos complementarios solo complementan lo vigente;
- lo que se salga de lo vigente no se usa;
- la mejora debe ser estructural, sin código para respuestas puntuales.

## 2. Diagnóstico

### 2.1 Evidencia en el corpus

| Fuente | Nivel | Texto relevante |
|---|---|---|
| SOR 2026-08, Art. 18.1.4 (pág. 188) | 1 | En **cadetes**: usar la cabeza para lanzar (tori) → shido; usarla para defender (uke) → shido. |
| SOR 2026-08, Art. 18.2.1 (pág. 190) | 1 | *Head diving* → hansoku-make; el atleta puede seguir en la competición. |
| Guía Explicativa, Decision 12 (pág. 50) | 2 | «Landing simultaneously as tori with head and shoulder, head and hand, head and knee is allowed and is not penalised». |
| Guía Explicativa, «Head defence» (pág. 61) | 2 | «Voluntary use of the head for defence … will be given hansoku-make», **sin limitarlo a una categoría**. Contradice el SOR 2026-08, que solo pone shido y solo en cadetes. Es criterio de una edición anterior. |

### 2.2 Recuperación (RRE), sin fallo

Sondeo offline con el motor real y las variables de entorno de `docker-compose.yml`, sobre 3 consultas en inglés técnico:
- llegan P188 (Art. 18.1.4) y P190 (Art. 18.2.1) entre los 8 primeros pasajes de evidencia;
- el contexto auxiliar trae la Guía (pág. 50 y págs. 61-65).

No se probaron consultas en español: su traducción necesita el LLM.

### 2.3 Causa: la síntesis y su verificación

1. **No había principio de tipicidad.** La regla 4 del prompt de ADA ya prohibía extender sanciones entre categorías, pero no entre **conductas**. El generador podía aplicar a una conducta más amplia (usar la cabeza) la sanción de una conducta más específica (clavarse).
2. **La doctrina no vigente se aceptaba como respaldo.** La regla 11 decía que el SOR prevalece «si discrepan», pero no excluía una sanción que **solo** aparece en la doctrina. La Guía, pág. 61, aporta un hansoku-make para la defensa con la cabeza en todas las categorías. Además, el verificador V4 trataba los pasajes de nivel 2 y 3 como respaldo válido de cualquier frase.

## 3. Cambios (2 archivos de `src/`, dentro del máximo de 3)

### 3.1 `src/ada_assistant.py`

- **Regla 4, nueva cláusula «Tipicidad de las Sanciones»:**
  - una sanción corresponde solo a la conducta que reúne **todos** los elementos que describe el pasaje, y dentro del ámbito que el propio pasaje fija;
  - no se aplica por analogía a una conducta distinta o más amplia, ni a una a la que le falte algún elemento;
  - si ninguna disposición vigente sanciona la conducta consultada en su ámbito, se declara «sin sanción expresa en el SOR vigente» en lugar de aplicar la sanción de la conducta más próxima.
- **Regla 11 (`complementary_sources_rule`), cláusula «Vigencia»:**
  - el SOR 2026-08 es la única edición vigente;
  - una sanción, prohibición, puntuación, criterio o ámbito que solo aparece en una fuente complementaria, o que contradice el SOR entregado, **no es vigente**. No se usa en las conclusiones ni se copia en `doctrine_quotes`; solo se declara en `limitations` como discrepancia descartada;
  - sí se permite la doctrina que aclara cómo se aplica una regla del SOR o delimita qué supuestos quedan dentro o fuera de ella. Ese es el caso de la Guía, pág. 50.

### 3.2 `src/answer_verification.py` (verificador V4)

- **`PROMPT`, punto 2:** una frase no tiene respaldo si atribuye una sanción a una conducta a la que le falta algún elemento de la conducta que sanciona el pasaje.
- **`SUPPORT_NOTE`:** una sanción, prohibición, puntuación o ámbito que solo aparece en un pasaje de nivel 2 o 3, o que contradice los pasajes SOR, no respalda la frase.

### 3.3 Tests: `tests/test_m11h_tipicidad_vigencia.py` (6, offline)

- la cláusula de vigencia está presente con y sin contexto auxiliar, y permite la doctrina aclaratoria;
- la regla de tipicidad está en el prompt de ADA;
- el verificador V4 incluye los dos criterios nuevos, y su `PROMPT` sigue formateándose con las mismas claves;
- **cero hardcodeo:** las cláusulas nuevas no contienen «cabeza», «head», «diving», «cadete», «junior», «senior», «hansoku» ni «shido».

### 3.4 Diff de `src/`

2 archivos: 14 líneas añadidas y 5 quitadas. Los únicos cambios en `src/` son textos de los prompts; no cambian la lógica, la recuperación ni los umbrales.

## 4. Verificación

- `pytest tests -m "not live"`: **1441 passed, 21 skipped, 5 xfailed, 0 failed** (319 s).
  - Los 5 xfailed son preexistentes: M6, salida del área.
  - Primer intento: el resumen se perdió por un error de permisos de Windows en la carpeta temporal de pytest. Se repitió con `--basetemp` propio.
- R@5 DEV: no se recalcula porque la recuperación no cambia. Lo cubre el test existente de M11 (≥ 0,790).

## 5. Cumplimiento de CLAUDE.md

| Regla | Estado |
|---|---|
| Rama distinta de `main` | Sí: `fix/m11h-tipicidad-sanciones` |
| Máximo 3 archivos de `src/` | 2 |
| Sin hardcodeo de casos | Sí, comprobado por un test |
| DIG-05 y DIG-09 | Sin cambios |
| Corpus, SHADOW, benchmarks y `test_sealed` | Sin cambios |
| Llamadas reales a Gemini o Groq | Ninguna |
| `pytest tests` | En verde |
| Commit | Pendiente de autorización |

## 6. Riesgos y puntos abiertos para el arquitecto y QA

1. **No verificado en vivo.** El efecto real sobre la respuesta generada necesita una A/B con Gemini, con autorización aparte. Consultas propuestas:
   - tori senior que cae a la vez con la cabeza y el hombro, sin clavarse → esperado: sin sanción;
   - uke junior que defiende con la cabeza sin clavarse → esperado: sin sanción expresa en el SOR vigente;
   - lo mismo en cadetes → esperado: shido (Art. 18.1.4);
   - clavada en cualquier categoría → esperado: hansoku-make (Art. 18.2.1).
2. **Riesgo de exceso de cautela.** La regla de vigencia compara con los pasajes SOR **entregados**. Si el RRE no entrega el pasaje SOR que respalda una aclaración legítima de la Guía, el generador podría descartarla. Hay que vigilarlo en la A/B.
3. **Doctrina desfasada en el corpus.** La Guía Explicativa contiene criterios anteriores al SOR 2026-08 (por ejemplo, la pág. 61). Ahora se mitiga en el prompt. Una solución de datos, que marque como no vigentes los fragmentos contradictorios en la capa Padre-Hijo, requiere que el Product Owner valide cada fragmento y sería otra misión.
4. **Desviación del protocolo, anterior a esta misión.** Los commits M11 a M11g (`450f7f3` … `679780c`) se hicieron directamente en `main`, que CLAUDE.md prohíbe. Además, `.agents/HANDOFF.md` y `BACKLOG.md` no recogen M11e, M11f ni M11g. Se recomienda que QA los revise y que se actualice la documentación.

## 7. Siguiente paso propuesto

1. Revisión del diff por QA.
2. Autorización del Product Owner para el commit en `fix/m11h-tipicidad-sanciones`.
3. A/B en vivo con Gemini (punto 6.1), con autorización expresa.
4. Merge a `main` y despliegue, solo con aprobación.
