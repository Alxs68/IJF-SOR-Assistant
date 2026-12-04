# A/B real con Gemini: M0 (2026-12-04)

- **Autorización:** prueba autorizada por el Product Owner el 2026-12-04, solo con Gemini. Groq quedó desactivado con una clave vacía en el proceso.
- **Brazos:**
  - **A:** `ADA_QUERY_DECOMPOSITION=0`, el flujo anterior;
  - **B:** `ADA_QUERY_DECOMPOSITION=1`, la ruta M1 a M4.
- **Configuración común:** los interruptores de producción de `docker-compose.yml` más `ADA_VERIFICATION_V4=1`. Modelo `gemini-flash-latest`.
- **Conjunto:** 5 consultas compuestas escritas para esta prueba. No se usaron benchmark ni `test_sealed`.
- **Datos completos:** `data/eval/m0_limpieza_2026_12_04/ab_gemini.json`.
- **Código medido:** el de M0 con la limpieza de ADA. La regla de caída lateral del RRE se pasó a un ancla después de lanzar la A/B, pero ninguna de las 5 consultas activa esa señal, así que su recuperación no cambia.

## Resumen

| ID | Consulta (abreviada) | A: estado | B: estado / tipo | Veredictos B | A s / B s | Tokens A / B |
|---|---|---|---|---|---|---|
| K1 | Cae sentado en la zona de seguridad + ne-waza: ¿qué hace el árbitro? ¿continuar? ¿mate? ¿puntuación? | SUCCESS (V4 retiró 4 frases) | SUCCESS / **COMPLETA** | Q1 CONDICIONAL, Q2 CONDICIONAL, Q3 CONDICIONAL, Q4 NO | 60.1 / 40.5 | 19 517 / 19 465 |
| K2 | Sale del área sin ser forzado: ¿sanción? ¿puntúa la técnica? | SUCCESS (retiró 1) | SUCCESS / **NO_CUBIERTA** | Q1 SIN_RESPALDO, Q2 SIN_RESPALDO | 15.0 / 69.9 | 13 605 / 21 787 |
| K3 | Entrenador da instrucciones fuera de las pausas: ¿consecuencia? ¿afecta al atleta? | SUCCESS | SUCCESS / PARCIAL (retiró 7) | Q1 CONDICIONAL, Q2 SIN_RESPALDO | 10.2 / 46.7 | 9 815 / 15 618 |
| K4 | Uke rodea la pierna de tori: ¿toketa? ¿segundos de osaekomi para ippon? | SUCCESS | SUCCESS / COMPLETA | Q1 SI, Q2 SI | 12.1 / 18.2 | 13 955 / 14 378 |
| K5 | Luxación de codo de pie con proyección: ¿permitida? ¿sanción? ¿puntúa? | **ABSTAIN** (validación de citas) | SUCCESS / **COMPLETA** | Q1 NO, Q2 CONDICIONAL, Q3 NO | 3.1 / 39.4 | 9 616 / 16 337 |

**Agregados:**
- éxito: A 4/5, B 5/5;
- subconsultas respaldadas en B: 10/13 (77 %);
- ninguna subconsulta sin pasaje recuperado (`uncovered_sub_ids` vacío en las 5);
- latencia media: A 20.1 s, B 42.9 s;
- tokens medios: A 13 302, B 17 517 (+32 %).

## Hallazgos

1. **B responde las consultas compuestas pregunta a pregunta.**
   - En K1, A solo contesta cuándo cantar mate y no dice si hay puntuación. B responde las 4 subconsultas con respaldo V4 y sin frases retiradas.
   - En K5, A se abstiene entera y B responde las 3.
2. **K2 muestra una incoherencia en B entre el resumen y `sub_answers`.**
   - El resumen verificado conserva «la técnica iniciada dentro… puede puntuar… [P151]».
   - En cambio, V4 retiró la frase equivalente de Q2 (`sin_frases_respaldadas`), que quedó como SIN_RESPALDO.
   - Por eso `response_kind=NO_CUBIERTA`, aunque hay una respuesta respaldada a Q2.
   - Causa probable: la verificación por subconsulta es más estricta que la del resumen con la misma frase.
   - Merece una misión de corrección: rehacer Q2 con el resumen, o alinear los criterios de V4.
3. **K2 Q1 (sanción por salir del área):** ninguno de los dos brazos recuperó la regla de shido por salir del área de combate. Es un problema de recuperación común a A y B, no de M1–M4.
4. **Coste:** B tarda más, porque hace la descomposición, la recuperación por subconsulta y una respuesta más larga verificada por partes. K2 y K3 pasaron de 10–15 s a 47–70 s, y K3 tuvo 7 frases retiradas.
5. **Pendiente de validación normativa:** el Product Owner debe validar los veredictos frente al reglamento, en especial K1 Q4 (NO), K4 y K5.

## Consulta clave K1 (brazo B)

**Descomposición (LLM, 4 subconsultas explícitas):**
- **Q1:** ¿Qué debe hacer el árbitro cuando uke cae sentado en la zona de seguridad y tori va a iniciar ne-waza?
- **Q2:** ¿Debe el árbitro permitir continuar a tori en ne-waza tras un lanzamiento hacia la zona de seguridad?
- **Q3:** ¿Debe el árbitro pronunciar mate cuando uke cae sentado en la zona de seguridad antes de que tori inicie ne-waza?
- **Q4:** ¿Debe otorgarse puntuación cuando uke cae sentado en la zona de seguridad?

**Veredicto unificado.**
- No se otorga puntuación por el lanzamiento, porque caer sentado no cumple el criterio de impacto sobre la espalda [P167].
- El árbitro debe permitir que tori continúe en ne-waza si se cumplen tres condiciones [P151]:
  - uke cayó a no más de 2 m dentro de la zona de seguridad;
  - tori aplica de inmediato osaekomi-waza, shime-waza o kansetsu-waza;
  - hay progresión.
- Si no hay acción inmediata, o se pierde el contacto sin continuación, debe anunciar mate [P156].

| Sub | Veredicto | Respuesta (resumida) | V4 | Pasajes citados |
|---|---|---|---|---|
| Q1 | CONDICIONAL | Permitir si la caída es ≤ 2 m en la zona de seguridad y tori aplica de inmediato osaekomi, shime o kansetsu con progresión; si no, mate | RESPALDADA, 0 frases retiradas | P151-S178, P156-S183, P161-S184 |
| Q2 | CONDICIONAL | Tori puede continuar si aplica ne-waza de inmediato, dentro de 2 m y con progresión | RESPALDADA, 0 | P151-S178 |
| Q3 | CONDICIONAL | No dar mate si tori encadena de inmediato ne-waza válido; mate si hay pérdida de contacto o no ataca de inmediato | RESPALDADA, 0 | P151-S178, P156-S183 |
| Q4 | NO | No hay puntuación: uke cayó sentado, no sobre la espalda | RESPALDADA, 0 | P167-S187 |

**Pasajes recuperados.**
- Presupuesto: 4 subconsultas, k=3, total 10, tope 12, 3 hilos.
- Evidencia (8 pasajes), con las subconsultas que cubre cada uno:

| Pasaje | Artículo | Subconsultas |
|---|---|---|
| P180-S194 | Art. 18.1.2 | Q1 |
| P159-S183 | GENERAL | Q1, Q2, Q3 |
| P161-S184 | Art. 11 | Q3 |
| P167-S187 | Art. 14 | Q4 |
| P174-S190 | Art. 17 | Q1 |
| P151-S178 | Art. 5 | Q2, Q4 |
| P156-S183 | GENERAL | Q2, Q3 |
| P154-S182 | Art. 9 | Q4 |

- Relacionados: P196-S205.
- Deduplicación: P160-S184 se descartó por similitud con P161-S184.

**Brazo A, la misma consulta:**
- respuesta solo sobre cuándo cantar «Mate!» (entrada no inmediata, más de 2 m o sin progresión) [P151, P161];
- V4 retiró 4 frases;
- no hay veredicto sobre la puntuación.
