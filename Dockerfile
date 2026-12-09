# Imagen de produccion ligera (Oracle Cloud ARM, ~2.5 GB de RAM): sin torch, sentence-transformers, scipy ni
# scikit-learn (requirements-prod.txt). El modelo denso se ejecuta con onnxruntime (RRE_DENSE_BACKEND=auto) y
# necesita <snapshot>/onnx/model.onnx en el volumen hf_cache: generarlo antes con scripts/export_onnx_snapshot.py.
# Imagen de desarrollo con PyTorch: docker build --build-arg REQUIREMENTS=requirements-dev.txt .
FROM python:3.12-slim

# Set system environment variables
ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    DEBIAN_FRONTEND=noninteractive

# Set working directory inside container
WORKDIR /app

# M15: sin paquetes de sistema (st.graphviz_chart renderiza el DOT en el navegador; no necesita graphviz).
# Usuario sin privilegios: su UID debe coincidir con el propietario de ./data en el host (build arg APP_UID,
# ver docker-compose.yml).
ARG APP_UID=1000
RUN useradd --uid ${APP_UID} --create-home --shell /usr/sbin/nologin appuser

# Install Python dependencies (produccion por defecto). Solo se copia el manifiesto elegido (cache de capas).
ARG REQUIREMENTS=requirements-prod.txt
COPY requirements-prod.txt ${REQUIREMENTS} ./
RUN pip install --no-cache-dir -r ${REQUIREMENTS}

# Busqueda densa: ONNX si el snapshot trae onnx/model.onnx (si no, PyTorch, que solo existe en la imagen de
# desarrollo). Canal de unidades v2 desactivado (Mision 9: no mejora la linea base).
# Cache de Hugging Face en ruta escribible por appuser (volumen hf_cache).
ENV RRE_DENSE_BACKEND=auto \
    RRE_UNIT_RETRIEVAL=0 \
    HF_HOME=/home/appuser/.cache/huggingface

# Copy the entire workspace code, static/ incluido (excluding items in .dockerignore)
COPY --chown=appuser:appuser . .

# PWA con Tornado (Streamlit 1.53): inyecta el <head> en index.html y copia manifest, service worker e iconos a la
# carpeta estatica de Streamlit, que se sirve en la raiz (como root: site-packages; antes de USER appuser)
RUN python scripts/pwa_server.py --patch-streamlit-index --install-streamlit-static \
    && mkdir -p /app/data/feedback "${HF_HOME}" \
    && chown -R appuser:appuser /app/data /home/appuser/.cache

USER appuser

# Expose Streamlit default port
EXPOSE 8501

# M15: salud del servidor Streamlit (python-slim no trae curl)
HEALTHCHECK --interval=30s --timeout=5s --start-period=90s --retries=3 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8501/_stcore/health', timeout=4)" || exit 1

# Run Streamlit application via PWA launcher (con Starlette sirve tambien los activos PWA via middleware)
CMD ["python", "scripts/pwa_server.py", "app.py", "--server.address=0.0.0.0", "--server.port=8501"]
