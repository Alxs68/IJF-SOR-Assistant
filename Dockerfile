# Imagen de produccion ligera (Oracle Cloud ARM, ~2.5 GB de RAM): sin torch, sentence-transformers, scipy ni
# scikit-learn (requirements-prod.txt). El modelo denso se ejecuta con onnxruntime (RRE_DENSE_BACKEND=auto) y
# necesita <snapshot>/onnx/model.onnx en el volumen hf_cache: generarlo antes con scripts/export_onnx_snapshot.py.
# Imagen de desarrollo con PyTorch: docker build --build-arg REQUIREMENTS=requirements.txt .
FROM python:3.12-slim

# Set system environment variables
ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    DEBIAN_FRONTEND=noninteractive

# Set working directory inside container
WORKDIR /app

# Install system dependencies (specifically Graphviz for Streamlit UI rendering)
RUN apt-get update && apt-get install -y --no-install-recommends \
    graphviz \
    && rm -rf /var/lib/apt/lists/*

# Copy dependencies manifests
COPY requirements.txt requirements-prod.txt ./

# Install Python dependencies (produccion por defecto)
ARG REQUIREMENTS=requirements-prod.txt
RUN pip install --no-cache-dir -r ${REQUIREMENTS}

# Busqueda densa: ONNX si el snapshot trae onnx/model.onnx (si no, PyTorch, que solo existe en la imagen de
# desarrollo). Canal de unidades v2 desactivado (Mision 9: no mejora la linea base).
ENV RRE_DENSE_BACKEND=auto \
    RRE_UNIT_RETRIEVAL=0

# Copy PWA static assets (manifest.json, service-worker.js, icons)
COPY static/ ./static/

# Copy the entire workspace code (excluding items in .dockerignore / .gitignore)
COPY . .

# Inject PWA <head> tags into Streamlit's static index.html as a defense-in-depth fallback
RUN python scripts/pwa_server.py --patch-streamlit-index

# Expose Streamlit default port
EXPOSE 8501

# Run Streamlit application via PWA launcher (serves /manifest.json, /service-worker.js, icons at root)
CMD ["python", "scripts/pwa_server.py", "app.py", "--server.address=0.0.0.0", "--server.port=8501"]
