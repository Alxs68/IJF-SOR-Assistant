"""Exporta model.onnx al snapshot local de all-MiniLM-L6-v2 para que produccion use ONNX sin PyTorch.

Se ejecuta UNA vez donde haya torch (equipo de desarrollo o la imagen actual con torch sobre el volumen hf_cache).
Con <snapshot>/onnx/model.onnx presente, RRE_DENSE_BACKEND=auto carga OnnxEmbedder (src/onnx_embedder.py) y la imagen
de produccion (requirements-prod.txt) ya no necesita torch ni sentence-transformers.

Seguridad:
  - Nunca descarga nada: solo lee el snapshot local (local_files_only).
  - Exporta a <destino>.tmp, compara con PyTorch (coseno >= 0.9999 en cada texto) y solo entonces lo mueve al destino.
  - Si el destino ya existe, no lo sobrescribe (salvo --force): lo verifica y termina.

Uso:
  python scripts/export_onnx_snapshot.py                    # snapshot de RRE_MODEL_PATH o de la cache de HF
  python scripts/export_onnx_snapshot.py --snapshot DIR --output FILE --corpus passages_candidate.json --force
Requiere: torch, transformers, sentence-transformers, onnx, onnxruntime, tokenizers.
"""
import argparse
import glob
import json
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from src.onnx_embedder import OnnxEmbedder, export_onnx  # noqa: E402

SNAPSHOT_GLOB = "~/.cache/huggingface/hub/models--sentence-transformers--all-MiniLM-L6-v2/snapshots/*"
DEFAULT_CORPUS = os.path.join(ROOT, "data", "processed", "rebuild_2026_08_corrected", "passages_candidate.json")
COS_MIN = 0.9999
QUERIES = [
    "¿Cuánto dura el combate en categoría cadete?",
    "head diving hansoku-make",
    "osaekomi 20 seconds ippon",
    "medidas de la manga del judogi sokuteiki",
    "Can the coach talk during the contest?",
    "Peut-on saisir la ceinture ?",
    "capital de Francia",
]


def find_snapshot(explicit=None):
    configured = explicit or os.environ.get("RRE_MODEL_PATH", "").strip()
    candidates = [configured] if configured else sorted(glob.glob(os.path.expanduser(SNAPSHOT_GLOB)), reverse=True)
    for path in candidates:
        if os.path.isfile(os.path.join(path, "modules.json")):
            return os.path.abspath(path)
    raise FileNotFoundError("No hay snapshot local de all-MiniLM-L6-v2 (use --snapshot o RRE_MODEL_PATH)")


def verification_texts(corpus_path):
    """Consultas de ejemplo + textos del corpus con la composicion de la matriz densa (encabezado + espacio + texto)."""
    texts = list(QUERIES)
    if corpus_path and os.path.isfile(corpus_path):
        with open(corpus_path, encoding="utf-8") as f:
            passages = json.load(f)
        texts += [f"{' / '.join(p.get('heading_path') or [])} {p.get('text_original', '')}".strip() for p in passages]
    return texts


def verify(snapshot, onnx_path, texts):
    """Coseno minimo y medio entre ONNX y PyTorch sobre los mismos textos."""
    import numpy as np
    from sentence_transformers import SentenceTransformer
    reference = SentenceTransformer(snapshot, local_files_only=True).encode(texts, normalize_embeddings=True)
    candidate = OnnxEmbedder(snapshot, onnx_path=onnx_path).encode(texts, normalize_embeddings=True)
    cos = (np.asarray(reference) * candidate).sum(axis=1)
    return float(cos.min()), float(cos.mean())


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--snapshot", help="carpeta del snapshot (por defecto RRE_MODEL_PATH o la cache de HF)")
    ap.add_argument("--output", help="destino (por defecto <snapshot>/onnx/model.onnx)")
    ap.add_argument("--corpus", default=DEFAULT_CORPUS, help="passages_candidate.json para verificar con el corpus")
    ap.add_argument("--force", action="store_true", help="re-exporta aunque el destino exista")
    a = ap.parse_args(argv)

    snapshot = find_snapshot(a.snapshot)
    output = os.path.abspath(a.output or os.path.join(snapshot, "onnx", "model.onnx"))
    texts = verification_texts(a.corpus)

    if os.path.exists(output) and not a.force:
        cos_min, cos_mean = verify(snapshot, output, texts)
        ok = cos_min >= COS_MIN
        print(json.dumps({"status": "YA_EXISTE" if ok else "EXISTENTE_NO_EQUIVALENTE", "output": output,
                          "texts": len(texts), "cos_min": round(cos_min, 7), "cos_mean": round(cos_mean, 7)}, indent=1))
        return 0 if ok else 1

    tmp = output + ".tmp"
    try:
        export_onnx(snapshot, tmp)
        cos_min, cos_mean = verify(snapshot, tmp, texts)
        if cos_min < COS_MIN:
            print(json.dumps({"status": "NO_EQUIVALENTE", "cos_min": cos_min, "threshold": COS_MIN}), file=sys.stderr)
            return 1
        os.replace(tmp, output)
    finally:
        if os.path.exists(tmp):
            os.remove(tmp)
    print(json.dumps({"status": "EXPORTADO", "snapshot": snapshot, "output": output,
                      "size_mb": round(os.path.getsize(output) / 2 ** 20, 1), "texts": len(texts),
                      "cos_min": round(cos_min, 7), "cos_mean": round(cos_mean, 7), "threshold": COS_MIN}, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
