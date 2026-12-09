# Historial de versiones — IJF SOR Assistant 2026

Versionado semántico (SemVer):
- **MAJOR:** cambios incompatibles o transformaciones importantes.
- **MINOR:** funcionalidades nuevas compatibles.
- **PATCH:** correcciones puntuales.

La versión de la aplicación está en `src/app_version.py`. La barra lateral la muestra y los reportes de usuario la registran. Es independiente de la edición del SOR (`corpus_config.version_label`, 14 de agosto de 2026).

## Sin publicar — M18 (glosario oficial ES→EN)

Consultas en español sobre sorteo, cabezas de serie, repechajes y términos del Apéndice D.

**Corregido**
- **Caso en producción:** «¿qué información hay de los sorteos?» respondía que el SOR no contiene información sobre sorteos. Ahora la Sección 5 (5.1 Draw Regulations, 5.3 Seeding) llega al prompt, aunque el traductor vierta «sorteos» como «raffles».
- **Léxico (`domain_lexicon`):** nuevo `OFFICIAL_TERM_GLOSSARY_ES_EN`, con términos de una o varias palabras («cabezas de serie» → seeding, «repechaje de cuartos de final» → quarter-final repechage, «falta de combatividad» → lack of combativity…). Los equivalentes salen de los títulos oficiales del SOR, alineados con la versión en español no oficial del Apéndice D (14/08/2026); de esa versión solo se toma vocabulario. Las entradas de una palabra se añaden a `SPANISH_TO_ENGLISH_SYNONYMS` sin pisar las existentes. Nuevo `QUERY_META_WORDS`: «información», «available»…
- **Traductor (ADA):** el prompt incluye los términos oficiales del glosario presentes en la consulta. Si el modelo los omite, se añaden entre paréntesis a la consulta de búsqueda; nunca se quita lo que escribió el modelo. La proyección local sin modelo aplica el glosario antes de traducir palabra por palabra.
- **RRE:** la tokenización y la proyección densa de la consulta aplican el glosario, y las palabras meta pasan a ser STOPWORDS. «Cabeza(s) de serie» ya no activa la alineación de acciones con la cabeza (Art. 18.2.1).
- **Tests:** `tests/test_m18_glosario_traductor.py` (21).

## v1.6.6 — 2026-12-08

M17: consultas multi-dominio (arbitraje + médico + entrenadores) sin pérdida de artículos por presupuesto ni abstención total por una referencia sin respaldo.

- **Detalle:** [`docs/deployment/RELEASE_v1.6.6_2026-12-08.md`](docs/deployment/RELEASE_v1.6.6_2026-12-08.md).

**Corregido**
- **RRE (`_retrieve_balanced_subqueries`):** mientras una subconsulta no aporta una familia de artículos propia (raíz de `article_id`), elige entre sus 3 siguientes candidatos el de una familia aún no seleccionada. Con el entrenador fusionado en otra subconsulta, el Art. 7.1 (P089) ya no queda fuera por el tope de 2 pasajes. `RRE_FAMILY_DIVERSITY=0` restaura el reparto anterior.
- **Validador normativo:** devuelve el detalle por frase (`findings`: tipo, valor, frase, si es podable) y acepta los términos de procedimiento en español cuando su equivalente canónico en inglés figura en la evidencia (`config/procedural_terms.json`).
- **ADA:** el sanitizador ya no abstiene toda la respuesta de inmediato. (a) Si se invoca un artículo del SOR vigente que no se entregó, se recupera con el re-ensamblado dirigido y se revalida. (b) Si una frase sigue sin respaldo, se retira solo esa frase y se deja nota en `limitations` (`decision_integrity.sanitizer_recovery`). (c) Se mantiene la abstención si cae la decisión principal, si el hallazgo es semántico o de ámbito, o si falla un control duro del DIG (DIG-05 y DIG-09 sin cambios).

## v1.6.5 — 2026-12-08

M12 (correcciones de estrés) y M13–M16 (limpieza estructural, sin cambios de comportamiento normativo).

- **Detalle:** [`docs/deployment/RELEASE_v1.6.5_2026-12-08.md`](docs/deployment/RELEASE_v1.6.5_2026-12-08.md).

**Corregido**
- **M12:** conjunciones huérfanas tras la poda de citas, duplicación «Art. Artículo», divisor de escenarios (disyunciones internas, tope de subconsultas implícitas) y renumeración de estados podados.

**Cambiado**
- **M13:** retirado código sin uso (`VectorStore.index_passage_corpus`, `scripts/audit_shadow_phase1.py`).
- **M14a/b:** sinónimos, reescrituras terminológicas y vocabularios de OOD, reranker y comandos arbitrales centralizados en `src/domain_lexicon.py`.
- **M14c:** mapa de figuras F1.3 y catálogo de códigos de infracción en `config/figure_section_map.json` y `config/penalty_catalog.json`.
- **M15:** Docker endurecido: sin `version`, `mem_limit`, solo `./data` montado (el código va en la imagen), usuario `appuser`, `HF_HOME` propio, `HEALTHCHECK`, sin `graphviz`; `.dockerignore` excluye `experiments/`, `data/eval/`, `docs/archive/` (`docs/guides/` se mantiene).
- **M16:** `fix_graph_reciprocity.py` migrado a `scripts/utils/`; históricos (`reports/`, `task.md`, `walkthrough.md`, `technical_defense_guide.md`) en `docs/archive/`; `requirements-prod.txt` con versiones fijadas y `requirements-dev.txt` para desarrollo y pruebas.

## v1.6.4 — 2026-12-08

Correcciones de M11h, M11i y M11j (integridad normativa de la síntesis y limpieza tras la poda de V4).

- **Detalle:** [`docs/deployment/RELEASE_v1.6.4_2026-12-08.md`](docs/deployment/RELEASE_v1.6.4_2026-12-08.md).
- **Tags anteriores:** `v1.6.3-m11i` (merge `3531b0a`). M11j en la rama `fix/m11j-sanitizacion-puntuacion-poda`.

**Corregido**
- **M11h:** tipicidad de las sanciones (sin analogía entre conductas), vigencia del SOR 2026-08 frente a la Guía y los complementarios, y concurrencia/especialidad (una regla especial solo desplaza a la general si regula la misma conducta). En ADA y V4.
- **M11i:** la sanción no tipificada en el SOR vigente solo puede aparecer en `limitations`; fidelidad a las premisas negativas de la consulta («sin X»). En ADA y V4.
- **M11j:** `tidy_punctuation` limpia la preposición de cita huérfana ante `)`, `]` o `,`, los paréntesis o corchetes vacíos, el espacio antes de un cierre y el punto doble que deja la poda de citas; el resumen recompuesto también se limpia.

## v1.6.0 — 2026-12-07

Cierre de M9a–M9d (corpus multifuente Padre-Hijo).

- **Detalle:** [`docs/deployment/RELEASE_v1.6.0_2026-12-07.md`](docs/deployment/RELEASE_v1.6.0_2026-12-07.md).

- **En `main` y desplegado en producción.** Versión 1.6.0 (`src/app_version.py`), decidida por el Product Owner; el tag Git sigue pendiente.
- **Commits:** M9a `f443e48`, M9b `bddc13b`, M9c `28ef545` (merge `05ea010`); M9d `de46453` (merge `f65b131`); corrección posterior en la rama `fix/m9d-rag-bridge-and-shadow-hash`.

**Añadido**
- **M9a, corpus multifuente:** `config/corpus_manifest.json` con 8 documentos y SHA-256 verificado al arrancar (SOR 2026-08 nivel 1, Guía Explicativa nivel 2, 6 complementarios nivel 3). Capa derivada Padre-Hijo en `data/derived/parent_child_v1/` (747 padres, 2313 hijos; 100 % de páginas útiles; tablas sin partir; diagramas marcados), generada con `scripts/build_parent_child_index.py` y auditada con `scripts/audit_chunks.py`.
- **M9b, recuperación Padre-Hijo:** canal BM25 + denso sobre los hijos que devuelve el padre completo, con expansión de remisiones (`cross_references`); `RRE_PARENT_CHILD=1` por defecto, peso 0,15. Hasta 7 subconsultas en la descomposición M1. R@5 DEV 0,758 → 0,790.
- **M9c, razonamiento arbitral:** ADA entrega la Guía (nivel 2) y los complementarios (nivel 3) en un bloque propio y pide `doctrine_quotes`; V4 los acepta como respaldo literal no decisorio, sin contarlos como huella SHADOW. El SOR sigue siendo obligatorio. Directrices por tema: jerarquía, ventaja unilateral y secuencia viciada, integridad del sistema de puntuación.
- **M9d, interfaz multidocumento:** separador de veredictos Q1…Q7, píldoras SOR garantizadas y píldoras de la Guía y demás documentos del manifiesto que abren su PDF en el visor.

**Corregido**
- Restos de puntuación tras reparar citas (`,,.` → `.`, «regido por y.» → «regido.»).
- `RagEngine.query()` reenvía `auxiliary_context` a la interfaz (antes `app.py` lo capturaba envolviendo ADA).
- El hash de entradas de `data/derived/shadow_units_v1/metadata.json` normaliza los saltos de línea de los archivos de texto: es idéntico en Windows y Linux (los PDF conservan el hash de sus bytes).
- El test de interfaz de M9d ya no falla en Windows por la codificación cp1252.

**Pendiente**
- Decisión del PO sobre fijar «yuko < 90°» en el prompt (AUD-01 y el texto literal del Art. 15 lo desaconsejan).
- Los `xfail` de M6 siguen abiertos.

## v1.5.0 — 2026-11-21

- **Commit funcional desplegado:** `dd43734`.
- **Release anterior:** v1.4.0.
- **Detalle:** [`docs/deployment/RELEASE_v1.5.0_2026-11-21.md`](docs/deployment/RELEASE_v1.5.0_2026-11-21.md).

**Añadido**
- Consulta por voz con la Web Speech API del navegador. La transcripción se añade al campo y nunca se envía sola (`20f24e8`).
- Verificación de respuestas V4, frase a frase (`37aa475`, `f59af92`).
- Citas interactivas en la respuesta, con enlace a la página del PDF oficial (`40d7ac9`).
- Integridad de referencias F1 y capa F3 en modo shadow, que solo registra (`40d7ac9`).

**Cambiado**
- La barra lateral se reorganiza; sus textos corresponden al comportamiento real y la versión es visible (`e2aacd0`, `827c5db`).
- Se muestran solo las evidencias que usa la respuesta (`504cb23`).
- La consulta del usuario se muestra como texto literal, con altura automática (`0f86677`).

**Corregido**
- Los enlaces PDF tenían el fragmento de página duplicado (`#page=N#page=N`) (`dd43734`).
- Seguridad del Markdown de la respuesta (D1) (`40d7ac9`).
- Contraste del campo de página del visor PDF (`e2aacd0`).

**Sin cambios:** la arquitectura de recuperación (RRE), el corpus SOR 2026-08, los embeddings, las dependencias y la imagen Docker.

## v1.4.0 — 2026-11-18

Se activan en producción las mejoras validadas de recuperación y generación: R1, DIG v2 y v3, R5a y R5b, JSON con esquema, respuesta unificada y R2. Detalle en [`docs/deployment/RELEASE_v1.4.0_2026-11-18.md`](docs/deployment/RELEASE_v1.4.0_2026-11-18.md).

## Versiones anteriores (tags Git)

| Versión | Fecha | Commit | Resumen |
|---|---|---|---|
| v1.3.0 | 2026-07-30 | `8dbf5eb` | MCP: herramientas Git de solo lectura (fase 3) |
| v1.2.1-oficial | 2026-07-30 | `103cc93` | MCP: auditoría administrativa y README |
| v1.2.0 | 2026-07-25 | `e7faae4` | Política de autonomía y gobernanza |
| v1.1.0 | 2026-07-24 | `cbfda90` | Corrección de las fuentes KUN piloto y caché del grafo |
