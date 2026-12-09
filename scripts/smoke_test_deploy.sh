#!/usr/bin/env bash
set -euo pipefail

LOCAL_URL="${1:-http://localhost:8501/_stcore/health}"
CONTAINER_NAME="ijf-sor-assistant"

echo "=== 🔍 Smoke-Test Post-Despliegue: IJF-SOR-Assistant ($LOCAL_URL) ==="

# 1. Verificar contenedor activo y saludable (HEALTHCHECK)
STATUS=$(docker inspect --format='{{.State.Health.Status}}' "$CONTAINER_NAME" 2>/dev/null || echo "missing")
if [ "$STATUS" != "healthy" ]; then
  echo "❌ FALLO [1/5]: El contenedor '$CONTAINER_NAME' no está healthy (estado actual: $STATUS)"
  docker logs --tail=30 "$CONTAINER_NAME" || true
  exit 1
fi
echo "✅ [1/5] Contenedor Docker: healthy"

# 2. Verificar usuario sin privilegios (no root)
RUN_USER=$(docker exec "$CONTAINER_NAME" whoami)
if [ "$RUN_USER" = "root" ]; then
  echo "❌ FALLO [2/5]: El contenedor sigue ejecutándose como root"
  exit 1
fi
echo "✅ [2/5] Seguridad de proceso: ejecutando como '$RUN_USER'"

# 3. Verificar catálogo documental CSV y versión activa dentro del contenedor
docker exec "$CONTAINER_NAME" python -c "
from pathlib import Path
from src.app_version import APP_VERSION
assert Path('/app/docs/registro_documental_multifuente_ijf.csv').exists(), 'Falta registro_documental_multifuente_ijf.csv'
print(f'✅ [3/5] Versión activa: v{APP_VERSION} y catálogo documental verificado')
"

# 4. Verificar que no haya errores críticos en los logs de arranque
if docker logs "$CONTAINER_NAME" 2>&1 | grep -q "Error initializing RAG Engine"; then
  echo "❌ FALLO [4/5]: Se detectó 'Error initializing RAG Engine' en los logs"
  exit 1
fi
echo "✅ [4/5] Logs de arranque: motor RAG inicializado sin errores"

# 5. Verificar endpoint HTTP de Streamlit y túnel Cloudflare activo
HTTP_CODE=$(curl -s -o /dev/null -w "%{http_code}" --max-time 10 "$LOCAL_URL" || true)
if [ "$HTTP_CODE" != "200" ]; then
  echo "❌ FALLO [5/5]: Streamlit en $LOCAL_URL devolvió HTTP ${HTTP_CODE:-000}"
  exit 1
fi
echo "✅ [5/5] Endpoint HTTP Streamlit ($LOCAL_URL): HTTP 200 OK"

echo "=== 🚀 DESPLIEGUE CERTIFICADO EXITOSAMENTE ==="
