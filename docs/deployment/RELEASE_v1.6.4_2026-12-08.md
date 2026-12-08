# Release v1.6.4 — IJF SOR Assistant 2026 (08-12-2026)

## Identificación

| Campo | Valor |
|---|---|
| Proyecto | IJF SOR Assistant |
| Línea | 2026 |
| Versión | **v1.6.4** |
| Fecha | 8 de diciembre de 2026 |
| Release anterior | v1.6.0 (07-12-2026); tag intermedio `v1.6.3-m11i` |
| Edición del SOR | 14 de agosto de 2026 (oficial), sin cambios |

**Por qué v1.6.4.** Versión PATCH según SemVer: solo correcciones compatibles en la síntesis, la verificación y la limpieza de texto. Sin cambios en el corpus ni en la recuperación.

**Fuente única de la versión:** `src/app_version.py`. La barra lateral muestra «Versión 1.6.4 · actualizada el 08-12-2026» y los reportes de usuario registran `app_version: "1.6.4"`.

## Contenido

El detalle está en la entrada v1.6.4 de [CHANGELOG.md](../../CHANGELOG.md):
1. **M11h:** tipicidad, vigencia del SOR 2026-08 y concurrencia de sanciones (merge `08e2252`).
2. **M11i:** vigencia estricta de las fuentes complementarias y fidelidad a las premisas negativas (merge `3531b0a`, tag `v1.6.3-m11i`).
3. **M11j:** limpieza tipográfica tras la poda de citas en V4 (rama `fix/m11j-sanitizacion-puntuacion-poda`).

## Pendiente

- Commit, merge a `main`, tag `v1.6.4` y despliegue en OCI: los hace el Product Owner.
