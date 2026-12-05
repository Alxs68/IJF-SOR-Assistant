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

## Texto completo K2–K5 (para auditoría normativa)

Textos tal como salieron tras V4. Las citas `[Pxxx-Sxxx]` abrevian `SOR-2026-08-Pxxx-Sxxx`.

### K2

**Consulta:** Un atleta sale del área de competición sin ser forzado mientras intenta una técnica, ¿qué sanción recibe? ¿puede puntuar la técnica que inició dentro?

**Brazo A** (SUCCESS)

- **Resumen:** Si un atleta sale del área de competición, la acción iniciada dentro puede puntuar siempre que continúe ininterrumpidamente en la proximidad del límite y a no más de dos metros en el área de seguridad [P151-S178]. Los pasajes del SOR 2026 entregados no contienen ninguna mención sobre la imposición de una sanción específica por salir del área de competición en esta situación [P151-S178].
- **Condiciones:** Regla general: Todas las acciones son válidas y pueden continuar sin mate si alguna parte del cuerpo de cualquiera de los atletas toca el área de competición y la acción comenzó dentro [P151-S178]. Cualquier técnica nueva aplicada cuando ambos atletas están fuera no será reconocida [P151-S178].
- **Pasajes recuperados:** P153-S182, P151-S178, P149-S177, P167-S187, P197-S207

**Brazo B** (SUCCESS, NO_CUBIERTA)

- **Resumen:** La sanción por salir del área no está contenida en los pasajes, pero la técnica iniciada dentro y continuada fuera puede puntuar bajo condiciones de proximidad [P151-S178].
- **Q1 · SIN_RESPALDO** — *¿Qué sanción recibe un atleta que sale del área de competición sin ser forzado mientras intenta una técnica?*  
  Los pasajes entregados no contienen información sobre la sanción específica de salida de área [P151-S178].  
  V4: SIN_RESPALDO (declarada_por_el_modelo); pasajes citados: P151-S178
- **Q2 · SIN_RESPALDO** — *¿Puede puntuar la técnica que el atleta inició dentro del área de competición?*  
  Los pasajes del SOR entregados no contienen respaldo suficiente para responder esta subconsulta.  
  V4: SIN_RESPALDO (sin_frases_respaldadas); pasajes citados: —
- **Condiciones:** Excepción a) La acción puede considerarse para puntuación si el lanzamiento continúa ininterrumpido en la proximidad del límite y no más de dos metros en el área de seguridad [P151-S178].
- **Pasajes recuperados:** P149-S177, P151-S178, P112-S143, P154-S182, P096-S114, P198-S208

### K3

**Consulta:** Un entrenador da instrucciones a su atleta durante el combate fuera de las pausas, ¿qué consecuencia tiene para el entrenador? ¿afecta al resultado del atleta?

**Brazo A** (SUCCESS)

- **Resumen:** Si un entrenador da indicaciones durante el combate fuera de las pausas, recibe un primer aviso y, en caso de repetición, es excluido del área de competición por el resto del día [P089-S104]. Los pasajes entregados no contienen información que indique que esta sanción al entrenador afecte directamente al resultado deportivo del atleta en el combate [P089-S104].
- **Condiciones:** Regla general: El entrenador solo puede dar instrucciones durante la pausa después de Mate! y antes de Hajime! [P089-S104]. Condición/Sanción: Si da indicaciones durante el combate recibe un primer aviso y en caso de repetición es excluido del área de competición por el resto del día [P089-S104].
- **Pasajes recuperados:** P089-S104, P116-S154, P197-S207, P236-S259, P195-S202

**Brazo B** (SUCCESS, PARCIAL)

- **Resumen:** El entrenador recibe una primera advertencia al dar indicaciones fuera del intervalo entre Mate! y Hajime!, y en caso de repetición es excluido del área de competición por el resto del día según [P089-S104].
- **Q1 · CONDICIONAL** — *¿Cuáles son las consecuencias para el entrenador cuando da instrucciones a su atleta durante el combate fuera de las pausas permitidas?*  
  El entrenador recibe una primera advertencia si es la primera infracción y, en caso de repetición, es excluido del área de competición por el resto del día conforme a [P089-S104].  
  V4: RESPALDADA; pasajes citados: P089-S104
- **Q2 · SIN_RESPALDO** — *¿Afecta al resultado del atleta el hecho de que su entrenador le dé instrucciones durante el combate fuera de las pausas?*  
  Los pasajes del SOR entregados no contienen respaldo suficiente para responder esta subconsulta.  
  V4: SIN_RESPALDO (sin_frases_respaldadas); pasajes citados: —
- **Condiciones:** Regla general: la labor de asesoramiento técnico solo está autorizada durante la pausa después de Mate! y antes de Hajime! [P089-S104]. Notificación: si el árbitro sanciona al entrenador, el Director de Arbitraje lo comunicará de inmediato al Director de Educación [P089-S104].
- **Pasajes recuperados:** P089-S104, P161-S184, P116-S154, P198-S208, P137-S177, P151-S178, P058-S074

### K4

**Consulta:** Durante una inmovilización, uke rodea con sus piernas una pierna de tori, ¿se anuncia toketa? ¿cuántos segundos de osaekomi hacen falta para ippon?

**Brazo A** (SUCCESS)

- **Resumen:** Durante una inmovilización, si el cuerpo o la pierna de tori están controlados por las piernas de uke, se debe anunciar toketa [P173-S190]. Para alcanzar la puntuación de ippon por osaekomi se necesitan 20 segundos [P152-S180].
- **Condiciones:** El deportista que aplica la técnica de osaekomi o sus variantes no debe tener su cuerpo o su pierna controlados por las piernas del oponente ni desde arriba ni desde abajo de la pierna [P173-S190].
- **Pasajes recuperados:** P173-S190, P174-S190, P152-S180, P167-S187, P177-S193

**Brazo B** (SUCCESS, COMPLETA)

- **Resumen:** Sí, el árbitro debe anunciar Toketa cuando el oponente controla la pierna o cuerpo de tori con sus piernas según [P173-S190]. Para alcanzar la puntuación de Ippon en osaekomi-waza, se requiere mantener la inmovilización durante 20 segundos conforme a [P167-S187].
- **Q1 · SI** — *Durante una inmovilización, si uke rodea con sus piernas una pierna de tori, ¿se anuncia toketa?*  
  Sí, según [P173-S190], si el atleta que aplica la inmovilización tiene su cuerpo o pierna controlados por las piernas del adversario, el árbitro debe anunciar Toketa.  
  V4: RESPALDADA; pasajes citados: P173-S190
- **Q2 · SI** — *¿Cuántos segundos de osaekomi hacen falta para puntuar ippon?*  
  Son necesarios 20 segundos de inmovilización continua tras la voz de Osaekomi para que se otorgue Ippon conforme a [P167-S187].  
  V4: RESPALDADA; pasajes citados: P167-S187
- **Condiciones:** Regla general: tori no debe tener su cuerpo ni su pierna o piernas controladas por las piernas de uke por arriba o por abajo; si esto ocurre tras anunciarse Osaekomi, el árbitro anunciará Toketa [P173-S190]. Excepción de continuidad: no se anuncia Toketa si el defensor hace puente sin contacto de la espalda pero el atacante mantiene el control inicial [P173-S190].
- **Pasajes recuperados:** P173-S190, P167-S187, P175-S191, P168-S188, P191-S198, P164-S186, P177-S193

### K5

**Consulta:** Un judoka aplica una luxación de codo estando de pie y proyecta al oponente, ¿está permitido? ¿qué sanción corresponde? ¿cuenta la proyección como puntuación?

**Brazo A** (ABSTAIN)

- Modo: Abstención (la respuesta IA no superó la validación de citas SOR primarias)

**Brazo B** (SUCCESS, COMPLETA)

- **Resumen:** No está permitido ejecutar una luxación de codo (kansetsu-waza) en tachi-waza junto con una técnica de proyección que aumente el riesgo de lesión y prive a uke de escape, infracción que se sanciona con hansoku-make directo [P191-S198]. La proyección no concede puntuación técnica alguna al infractor y su oponente es declarado vencedor por ippon [P191-S198].
- **Q1 · NO** — *Un judoka aplica una luxación de codo estando de pie y proyecta al oponente, ¿está permitido?*  
  No está permitido: aplicar kansetsu-waza en tachi-waza combinado con una técnica de proyección que conlleve mayor riesgo de lesión y sin opción de escape para uke está estrictamente prohibido [P191-S198].  
  V4: RESPALDADA; pasajes citados: P191-S198
- **Q2 · CONDICIONAL** — *¿Qué sanción corresponde cuando un judoka aplica una luxación de codo estando de pie y proyecta al oponente?*  
  Corresponde hansoku-make directo si la luxación en tachi-waza se ejecuta con o sin técnica de proyección generando un alto riesgo de lesión donde uke no tiene posibilidad de escapar, ejecutada con una o dos manos sobre un brazo [P191-S198].  
  V4: RESPALDADA; pasajes citados: P191-S198
- **Q3 · NO** — *¿Cuenta la proyección como puntuación cuando se aplica una luxación de codo estando de pie y se proyecta al oponente?*  
  La proyección no otorga puntuación a quien la ejecuta; al sancionarse la infracción con hansoku-make, es el oponente quien gana el combate por ippon [P191-S198].  
  V4: RESPALDADA; pasajes citados: P191-S198
- **Condiciones:** Constituye infracción sancionada con hansoku-make cuando se aplica kansetsu-waza en tachi-waza «without a judo throwing technique or with a judo throwing technique with a higher risk of injury, where uke has no possibility to escape, performed with one or two hands on one arm» [P191-S198]. Como requisito previo imperativo, el árbitro central «must consult with the IJF Head Referee Director(s) and/or the IJF Referee Supervisor(s)» antes de otorgar el hansoku-make [P191-S198].
- **Pasajes recuperados:** P191-S198, P184-S194, P168-S188, P159-S183, P157-S183, P149-S177

## Auditoría técnica previa a la validación del Product Owner (2026-12-04)

| ID | Observación | Acción |
|---|---|---|
| K1 Q4 | **Veredicto NO probablemente erróneo.** El Art. 15 del SOR 2026 (P168-S188) valora como **yuko** «Landing on both buttocks, close to 90 degrees to the front, 90 degrees or more to the rear (yuko and no shido)» y «Landing on one buttock». B citó solo P167 (criterios de ippon), porque la recuperación de Q4 no trajo P168. | Corregida la recuperación (ver abajo). Hay que repetir K1 con Gemini para confirmar el veredicto. |
| K2 | El resumen conservaba «puede puntuar… [P151]» y, a la vez, Q2 quedaba en SIN_RESPALDO tras la verificación. Q1 (sanción por salir del área) no tiene respaldo en ningún brazo: no se recuperó la regla de shido. | M5 corrige la incoherencia: Q2 toma la frase verificada del resumen y K2 pasaría a PARCIAL. Lo de Q1 queda para M6, porque es de recuperación. |
| K3 | Q2 en SIN_RESPALDO coincide con A («los pasajes no indican que afecte al resultado»). Correcto con la evidencia entregada. | Ninguna. |
| K4 | Q1 (toketa) correcto según P173. Q2 (20 s para ippon) cita P167, que contiene «20 seconds after the announcement of Osaekomi!»; A citó P152 («a) Ippon: 20 seconds»), que es la tabla de tiempos. Ambas citas respaldan la cifra. | Ninguna. |
| K5 | Q1 dice que una luxación de codo de pie con proyección «no está permitida» sin matiz. El pasaje (P191) sanciona con hansoku-make el kansetsu-waza en tachi-waza «without a judo throwing technique or with a judo throwing technique with a higher risk of injury, where uke has no possibility to escape». Q2 sí recoge esa condición (CONDICIONAL). | Pendiente del Product Owner: decidir si Q1 debía ser CONDICIONAL. |

**Recuperación de «cae sentado» (`src/domain_lexicon.py`):**
- el léxico ya convertía `sentado`/`glúteo(s)`/`nalga(s)` en «buttock», pero la subconsulta técnica de M1 está en inglés («uke lands sitting») y el canal principal del RRE trabaja sobre esa forma;
- se añaden `sitting` → «sitting buttock landing» y `seated` → «seated buttock landing»;
- con los interruptores RRE de producción, la subconsulta K1 Q4 recupera en el top-3 **P172-S189** («h) Landing on one buttock… : yuko») y **P168-S188** (lista de yuko, «Landing on both buttocks»).
- Se probó también ampliar las entradas españolas con «buttocks … landing», y se descartó: diluía el token «buttock» y hacía perder P172 en las narrativas multi-evento (4 tests).

## Re-verificación con Gemini de K1 y K2 tras `c499329` (2026-12-04)

- **Autorización:** el Product Owner autorizó solo K1 y K2, brazo B (`ADA_QUERY_DECOMPOSITION=1`).
- **Configuración:** la misma que en la A/B. Solo Gemini.
- **Datos:**
  - `data/eval/m0_limpieza_2026_12_04/recheck_k1_k2.json`, primera pasada de K1 y K2;
  - `recheck_k1_retry.json`, repetición única de K1.

### K1, primera pasada: ABSTAIN (incidencia del proveedor, no de M5 ni del léxico)

- **Modelo:** el análisis lo resolvió `gemini-flash-lite-latest`, no `gemini-flash-latest`.
- **Verificador:** V4 quedó en modo **REDUCIDA**, sin veredicto completo del verificador LLM. En ese modo decide el DIG completo, que falló DIG-05, DIG-06, DIG-07 y DIG-09 y abstuvo toda la consulta. Es el comportamiento conservador previsto.
- **Recuperación:** ya era correcta. P168-S188 quedó asignado a Q1 y Q4.
- **Acción:** se repitió K1 una sola vez, registrando esta vez el verificador y el proveedor.

### K1, repetición: SUCCESS / COMPLETA

- **Modelos:** `gemini-flash-latest` para el análisis; verificador `gemini-3.8-flash`, con salida completa y STOP.
- **Tokens:** 22 101 en total.
- **DIG:** sin fallos.
- **V4:** retiró 3 frases, ninguna de `sub_answers`.

**Pasajes por subconsulta** (presupuesto: 4 subconsultas, k=3, total 10):

| Sub | Pasajes |
|---|---|
| Q1 | P174, P159, P161 |
| Q2 | P159, P167, P151 |
| Q3 | P174, P161 |
| Q4 | **P172-S189, P167-S187, P168-S188** |

Además, P163 (sin subconsulta asignada) y, como relacionado, P196.

**Veredicto unificado.**
- El árbitro debe otorgar **yuko** por la caída sobre los glúteos, si la técnica se inició válidamente y terminó a no más de 2 metros en el área de seguridad [P151], [P168].
- Debe permitir que tori continúe en ne-waza sin cantar mate, si inicia de inmediato osaekomi, shime o kansetsu con progresión [P151], [P159].
- Si no hay acción inmediata, se rebasan los 2 metros o no hay progreso evidente, debe cantar mate [P151], [P161].

| Sub | Veredicto | Respuesta | V4 | Pasajes citados |
|---|---|---|---|---|
| Q1 | CONDICIONAL | Otorgar yuko si la caída sentado cumple los criterios dentro de los 2 m, y permitir que tori continúe en ne-waza si aplica de inmediato osaekomi, shime o kansetsu con progresión | RESPALDADA | P151 |
| Q2 | CONDICIONAL | Permitir continuar solo si terminó a ≤ 2 m en el área de seguridad, con osaekomi, shime o kansetsu inmediatos y con progresión | RESPALDADA | P151 |
| Q3 | CONDICIONAL | Mate si tori no continúa de inmediato, si se superan los 2 m o si no hay progresión | RESPALDADA | P151, P161 |
| Q4 | CONDICIONAL | **Se otorga yuko** si la proyección se inició válidamente, terminó a ≤ 2 m en el área de seguridad y la caída es sobre uno o ambos glúteos | RESPALDADA | **P151, P168** |

**Frases retiradas por V4:**
- dos frases que empezaban por «4)» y «Estado 4», retiradas en la capa 1c por «cifras sin respaldo ['4']». La capa 1c toma los números de enumeración por cifras afirmadas: es un **falso positivo nuevo** a corregir;
- una frase de condiciones, retirada en la capa 2: atribuía a la caída sobre los glúteos la excepción del estómago, las caderas o las rodillas, que el SOR aplica a la caída de lado.

**Conclusión K1:**
- confirmado: Q4 pasa de «NO» a **yuko (CONDICIONAL)** citando P168-S188;
- P172-S189 se recuperó para Q4, pero el modelo no lo citó;
- pendiente del Product Owner: validar si la condición de los 2 m en el área de seguridad debe acompañar al yuko, o si basta con que la técnica fuera válida según el Art. 5.

### K2: SUCCESS / PARCIAL (antes NO_CUBIERTA)

- **Modelo:** `gemini-flash-lite-latest`. V4 en modo LLM, sin frases retiradas.

| Sub | Veredicto | Respuesta | V4 |
|---|---|---|---|
| Q1 | SIN_RESPALDO | Declarada por el modelo: los pasajes no contienen la sanción por salir del área | `declarada_por_el_modelo` |
| Q2 | **SI** | Una técnica iniciada dentro es válida y puede continuar si alguna parte del cuerpo de los atletas toca el área de competición | RESPALDADA, P151, **0 frases retiradas** |

- **Conclusión K2:** la incoherencia desaparece, pero **M5 no se activó en esta pasada**, porque la frase de Q2 se verificó directamente (no hay `source: resumen_verificado`). El mecanismo M5 solo está comprobado con los 5 tests deterministas.
- Q1 sigue sin respaldo, porque no se recupera la regla de shido por salir del área (M6).

## M8: dimensiones de decisión y nodo correlativo; prueba en vivo de K1, K2 y K5 (2026-12-04)

### Validación normativa del Product Owner (K5)

- La luxación de pie **está prohibida siempre**. Lo que depende del caso es la consecuencia:
  - riesgo mínimo (uke puede escapar o evitarla): sanción leve;
  - riesgo alto o posibilidad de lesión (incluida la proyección): sanción grave;
  - además, el árbitro debe **detener el combate de inmediato** en cuanto ve el intento.
- La seguridad del competidor va primero.
- El SOR recoge los tres criterios en pasajes distintos:
  - P161-S184: detención inmediata ante el intento;
  - P187-S194: gradación de menor riesgo;
  - P191-S198: gradación de mayor riesgo.
- En la A/B, la recuperación solo había entregado P191.

### Cambios (estructurales, sin artículos, sanciones ni técnicas en el código o el prompt)

- **`src/query_decomposition.py`:**
  - nueva regla 12 del prompt: cuando la consulta evalúa la validez, la prohibición o la consecuencia de una acción en combate, se cubren como subconsultas propias, implícitas si el usuario no las pidió, (a) el control del combate por el árbitro (continuar o detener) y (b) la gradación de la consecuencia (severidad, riesgo, atenuantes y agravantes);
  - se decodifican las entidades HTML que a veces devuelve el modelo (`&iquest;Est&aacute;…`).
- **`src/rre_engine.py`:** `_correlated_nodes` sigue cada remisión explícita del grafo hasta el artículo citado y elige el apartado paralelo. Es el pasaje con una frase similar (≥ 0.5) a la frase que remite, es decir, la misma conducta con otra gradación.
  - Con presupuesto sobrante, el reparto equilibrado lo añade antes del relleno global, y el pasaje hereda las subconsultas de su origen.
  - Ejemplo en el corpus: P191 ↔ P187, similitud 0.886.

### Resultado en vivo (brazo B, `ADA_QUERY_DECOMPOSITION=1`; datos en `live_k1_k2_k5.json`)

**Incidencias del proveedor en esta corrida:**
- `gemini-flash-latest` agotó el tiempo en K1 y K2, que respondieron con `gemini-flash-lite-latest`;
- en K5, el verificador V4 agotó el tiempo (35 s): modo REDUCIDA y DIG completo;
- la repetición de K1 y K5 falló con **HTTP 402, créditos prepago de Gemini agotados**, sin ninguna llamada; esos resultados se descartaron.

| ID | Estado | Recuperación | Respuesta |
|---|---|---|---|
| K1 | PARCIAL (lite) | Q3/Q4 → **P172 y P168** (yuko); P161 también entra | Q1 SI, Q2 SI [P151]; **Q3 y Q4 SIN_RESPALDO**: el modelo lite citó P171, un pasaje no entregado, en lugar de P172, y la capa 1b retiró la frase. El texto retirado decía «recibe yuko». |
| K2 | PARCIAL (lite) | La dimensión de control (Q2, implícita) recupera **P160-S184** (excepciones al mate en el límite, «no more than two metres») | Q1 SIN_RESPALDO (sanción por salir: sigue sin recuperarse); **Q2 SI** (no mate hasta 2 m) [P160]; Q3 SI [P151] |
| K5 | ABSTAIN (verificador agotó el tiempo) | Las 5 subconsultas (3 explícitas, más control y gradación) recuperan **P191, P187 (correlativo) y P161** | Sin respuesta visible: el DIG completo falló DIG-06/07 en modo REDUCIDA |

**Conclusión:**
- **Recuperación:** objetivo cumplido. K5 entrega los tres pasajes que validó el Product Owner, y K1 los de yuko.
- **Respuesta:** queda **sin confirmar** con el modelo principal; los tiempos de espera y el 402 lo impidieron.
- **Para la luz verde:** hace falta recargar los créditos y repetir K1 y K5.

## Re-verificación final de K1 y K5 tras la actualización de modelos (2026-12-04)

**Cambios previos (estructurales):**
- `src/llm_provider.py`: lista de modelos vigentes, sin `gemini-2.5-flash` ni la familia 1.5, que dan 404 a las claves nuevas. Además, ante HTTP 503 se espera 2 s y luego 4 s, reintentando el mismo modelo antes de pasar al siguiente (`call_with_503_backoff`, configurable con `LLM_503_BACKOFF`).
- `src/ada_assistant.py`: la cascada analítica pasa a `gemini-flash-latest` → `gemini-3.5-flash-lite` → `gemini-4-hydrogen` y, como último recurso, el modelo base y Groq. El verificador V4 también usa la espera ante 503.
- Los modelos se confirmaron con la lista de modelos de la API (sin generación).
- Clave nueva de nivel gratuito: los 402 ya no se repiten.

**Corrida (brazo B, `ADA_QUERY_DECOMPOSITION=1`, 5 s de pausa entre consultas; datos en `live_k1_k5_final.json`):**

| ID | Estado | Modelo de la respuesta | Causa |
|---|---|---|---|
| K1 | ABSTAIN (DIG-05, DIG-06) | `gemini-3.5-flash-lite` | `gemini-flash-latest` agotó el tiempo (35 s) en el análisis y en el verificador: V4 en modo REDUCIDA y DIG completo |
| K5 | ABSTAIN (DIG-07) | `gemini-3.5-flash-lite` | Igual que K1. Además la descomposición también agotó el tiempo (división de respaldo, sin subconsultas M8) y el modelo lite citó P255, un pasaje no entregado (la capa 1b retiró la frase) |

**Recuperación:**
- **K1:** la descomposición con el modelo funcionó, con las dimensiones M8 (Q2 gradación, Q4 control). Entrega **P168 y P172** (yuko) y **P161** (mate).
- **K5:** con la división de respaldo, entrega P184 y P179 (Art. 18.1.2) y P254.

**Conclusión:**
- No hubo ningún 503 en esta corrida: la espera ante 503 no llegó a actuar.
- El bloqueo es **la latencia de `gemini-flash-latest`**: con esta clave supera los 35 s de `LLM_TIMEOUT_GEMINI_SECS`. Afecta al verificador, al análisis y a la descomposición.
- Sin verificador, el DIG completo se abstiene por diseño.
- Las respuestas de K1 y K5 **siguen sin confirmar**; el merge sigue bloqueado.

## Verificación final en vivo de K1 y K5 con la clave recargada (2026-12-05)

**Contexto:** enrutador de 3 niveles (`9f78eac`), brazo B (`ADA_QUERY_DECOMPOSITION=1`), clave de Gemini con créditos recargados. Groq desactivado en el arnés. Respondió siempre el nivel `gemini_free`.

| Corrida | Configuración | K1 | K5 |
|---|---|---|---|
| 1 | Tope de salida 4096, plazo por llamada 35 s | **SUCCESS**, COMPLETA (88 s) | ABSTAIN, `DIG-00_TRUNCADO`: dos cortes por `MAX_TOKENS` (unos 2.300 tokens de razonamiento) |
| 2 | `LLM_MAX_OUTPUT_TOKENS=8192`, plazo 35 s | no se repitió | ABSTAIN, modo local: la síntesis agotó los 35 s |
| 3 | `LLM_MAX_OUTPUT_TOKENS=8192`, `LLM_TIMEOUT_GEMINI_SECS=60` | no se repitió | **SUCCESS**, COMPLETA (56 s) |

Datos: `data/eval/m0_limpieza_2026_12_04/live_k1_k5_recarga_4096.json`, `live_k5_8192_35s.json` y `live_k5_8192_60s.json`.

**K1** (coincide con la validación del Product Owner):
- Yuko por la caída sentado (P169, P172).
- Continuar en ne-waza solo si la acción es inmediata y sin interrupción; si no, mate (P159).
- Límite de 2 m del área de seguridad (P161).
- Las 3 subconsultas quedan RESPALDADAS.

**K5** (coincide con la validación del Product Owner):
- Prohibido.
- Shido si el riesgo es menor y uke puede escapar (P187).
- Hansoku-make si el riesgo es mayor y uke no puede escapar (P191), con consulta previa a la dirección de arbitraje.
- Mate inmediato (P161).
- La proyección no puntúa.
- Las 5 subconsultas quedan RESPALDADAS.
- DIG sin fallos y V4 en modo LLM, sin frases retiradas.

**Coste y tiempo de K5 (corrida 3):**
- Una sola llamada de síntesis: 28 s, `STOP`, sin truncado, 1.758 tokens de razonamiento.
- Tokens totales: 22.085 (análisis 13.005; verificador 9.545).

**Conclusión:**
- K1 y K5 dan una respuesta correcta y verificada.
- La configuración de producción queda fijada en `docker-compose.yml`: `LLM_MAX_OUTPUT_TOKENS=8192` (recomendación de la auditoría del 2026-12-02) y `LLM_TIMEOUT_GEMINI_SECS=60`, dentro del plazo global de 90 s por consulta.
- No se tocó código fuente.
- K1 pasó con los límites más estrictos de la corrida 1; los nuevos solo dan más margen.
