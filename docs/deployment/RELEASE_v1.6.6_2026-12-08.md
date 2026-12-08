# Release v1.6.6 — IJF SOR Assistant 2026 (08-12-2026)

## Identificación

| Campo | Valor |
|---|---|
| Proyecto | IJF SOR Assistant |
| Línea | 2026 |
| Versión | **v1.6.6** |
| Fecha | 8 de diciembre de 2026 |
| Release anterior | v1.6.5 (08-12-2026) |
| Edición del SOR | 14 de agosto de 2026 (oficial), sin cambios |

**Por qué v1.6.6.** Versión PATCH según SemVer: corrección compatible en la recuperación multi-subconsulta y en el control normativo final. Sin cambios en el corpus.

## Contenido (M17)

Ver la entrada v1.6.6 de [CHANGELOG.md](../../CHANGELOG.md). Origen: en v1.6.5 la consulta multivariante de cadetes (reverse seoi-nage, cabeza en el tatami, tercera hemorragia e insulto del entrenador) perdió el Art. 7.1 (P089) y terminó en abstención total del sanitizador.

- `src/rre_engine.py`: diversidad de familias de artículos en el reparto equilibrado entre subconsultas (`RRE_FAMILY_DIVERSITY`, activa por defecto).
- `src/normative_validator.py`: hallazgos por frase y equivalencia ES→EN de procedimientos (`config/procedural_terms.json`).
- `src/ada_assistant.py`: degradación escalonada del sanitizador (re-ensamblado dirigido → poda selectiva → abstención solo si cae la decisión principal o un control duro).

## Riesgo conocido (no corregido en M17)

El validador acepta un subapartado si existe su artículo padre en la evidencia. El SOR repite numeraciones entre secciones (Art. 7 de las reglas de arbitraje y 7.1 de Entrenadores), así que «Art. 7.1» puede darse por respaldado con el Art. 7 de arbitraje.

## Pendiente

- Commit, merge a `main`, tag `v1.6.6` y despliegue en OCI: los hace el Product Owner.
- Validación live de la consulta original (requiere autorización de llamadas a Gemini).
