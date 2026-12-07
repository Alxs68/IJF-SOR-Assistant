# Release v1.6.0 — IJF SOR Assistant 2026 (07-12-2026)

## Identificación

| Campo | Valor |
|---|---|
| Proyecto | IJF SOR Assistant |
| Línea | 2026 |
| Versión | **v1.6.0** |
| Fecha | 7 de diciembre de 2026 |
| Release anterior | v1.5.0 (21-11-2026) |
| Commit de la subida de versión | `be9765b` (`chore(release): bump version to v1.6.0 (M9a-M9d closure)`) |
| Edición del SOR | 14 de agosto de 2026 (oficial), sin cambios |

**Por qué v1.6.0.** Versión MINOR según SemVer: añade funcionalidades compatibles (corpus multifuente Padre-Hijo y razonamiento arbitral con documentos de nivel 2-3) sin cambios incompatibles.

**Fuente única de la versión:** `src/app_version.py`. La barra lateral muestra «Versión 1.6.0 · actualizada el 07-12-2026» y los reportes de usuario registran `app_version: "1.6.0"`.

## Contenido

Cierre de M9a–M9d; el detalle está en la entrada v1.6.0 de [CHANGELOG.md](../../CHANGELOG.md):
1. **M9a:** manifiesto multifuente con SHA-256 verificado al arrancar e índice derivado Padre-Hijo.
2. **M9b:** canal de recuperación Padre-Hijo en el RRE (R@5 DEV 0,758 → 0,790).
3. **M9c:** razonamiento arbitral con la Guía Explicativa (nivel 2) y los reglamentos complementarios (nivel 3) como respaldo literal no decisorio.
4. **M9d:** interfaz multidocumento (píldoras por documento y separador de veredictos).

## Pendiente

- Tag Git `v1.6.0`: lo crea el Product Owner.
