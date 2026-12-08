# Release v1.6.5 — IJF SOR Assistant 2026 (08-12-2026)

## Identificación

| Campo | Valor |
|---|---|
| Proyecto | IJF SOR Assistant |
| Línea | 2026 |
| Versión | **v1.6.5** |
| Fecha | 8 de diciembre de 2026 |
| Release anterior | v1.6.4 (08-12-2026) |
| Edición del SOR | 14 de agosto de 2026 (oficial), sin cambios |

**Por qué v1.6.5.** Versión PATCH según SemVer: correcciones de M12 y limpieza estructural M13–M16 sin cambios en el corpus ni en las reglas normativas.

**Fuente única de la versión:** `src/app_version.py`.

## Contenido

Ver la entrada v1.6.5 de [CHANGELOG.md](../../CHANGELOG.md).

## Requisitos antes de desplegar en OCI (M15)

El contenedor ya no corre como root ni monta todo el repositorio:

1. **Código en la imagen:** cada despliegue requiere `docker compose up -d --build` (ya no basta con `git pull`).
2. **UID de `appuser`:** debe coincidir con el propietario de `./data` en el host. Si `id -u` no es 1000, exportar `APP_UID=$(id -u)` (o fijarlo en `.env` de compose) antes del build.
3. **Volumen `hf_cache`:** pasa de `/root/.cache/huggingface` a `/home/appuser/.cache/huggingface`. El volumen existente es de root; darle propiedad una sola vez:
   `docker run --rm -v <proyecto>_hf_cache:/v python:3.12-slim chown -R ${APP_UID:-1000}:${APP_UID:-1000} /v`
4. **Permisos de `./data`:** `data/feedback/` y `data/usage_metrics.json` deben ser escribibles por ese UID (`ls -ln data`).
5. **Memoria:** `mem_limit` por defecto 2 GB (`APP_MEM_LIMIT` para ajustarlo).
6. **Instancia experimental (`deploy/exp/`):** monta `hf_cache_prod` en la nueva ruta de `HF_HOME` (solo lectura).

## Pendiente

- Commit, merge a `main`, tag `v1.6.5` y despliegue en OCI: los hace el Product Owner.
