"""Equivalencia numerica del embedder ONNX con el modelo PyTorch y con la matriz densa precalculada del corpus."""
import glob
import json
import os
import shutil
import subprocess
import sys

import numpy as np
import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
for _p in (ROOT, os.path.join(ROOT, "src")):
    if _p not in sys.path:
        sys.path.insert(0, _p)

pytest.importorskip("onnxruntime")
pytest.importorskip("tokenizers")

from src.onnx_embedder import OnnxEmbedder, export_onnx, find_onnx_model  # noqa: E402

DATA_DIR = os.path.join(ROOT, "data", "processed", "rebuild_2026_08_corrected")
COS_MIN = 0.9999
TOP_K = 10
QUERIES = [
    "¿Cuánto dura el combate en categoría cadete?",
    "tiempo de combate y duracion golden score",
    "puede usar defensa con la cabeza",
    "cadetes estrangulacion desmayo repesca",
    "medidas de la manga del judogi sokuteiki",
    "pesaje oficial aleatorio tolerancia",
    "shido por pasividad y falta de combatividad",
    "agresión al árbitro fuera del tatami",
    "intervencion medica por sangrado",
    "agarre de pierna leg grabbing sancion",
    "osaekomi 20 seconds ippon",
    "head diving hansoku-make",
    "Can the coach talk during the contest?",
    "Peut-on saisir la ceinture ?",
    "colores autorizados del judogi blanco azul",
    "fusen-gachi failure to appear",
    "capital de Francia",
    "golden score",
]
SNAPSHOT_FILES = ("config.json", "modules.json", "sentence_bert_config.json", "tokenizer.json", "tokenizer_config.json",
                  "special_tokens_map.json", "vocab.txt", os.path.join("1_Pooling", "config.json"))


def _snapshot():
    configured = os.environ.get("RRE_MODEL_PATH", "").strip()
    pattern = os.path.expanduser("~/.cache/huggingface/hub/models--sentence-transformers--all-MiniLM-L6-v2/snapshots/*")
    for path in ([configured] if configured else []) + sorted(glob.glob(pattern), reverse=True):
        if os.path.isfile(os.path.join(path, "modules.json")):
            return path
    return None


@pytest.fixture(scope="module")
def onnx_dir(tmp_path_factory):
    """Snapshot ligero: archivos del tokenizador y configuracion + onnx/model.onnx, SIN los pesos PyTorch."""
    snap = _snapshot()
    if snap is None:
        pytest.skip("No hay snapshot local de all-MiniLM-L6-v2")
    target = tmp_path_factory.mktemp("minilm_onnx")
    for rel in SNAPSHOT_FILES:
        src = os.path.join(snap, rel)
        if os.path.isfile(src):
            os.makedirs(os.path.dirname(os.path.join(target, rel)), exist_ok=True)
            shutil.copy(src, os.path.join(target, rel))
    ready = find_onnx_model(snap)
    if ready:
        os.makedirs(target / "onnx", exist_ok=True)
        shutil.copy(ready, target / "onnx" / "model.onnx")
    else:
        for mod in ("torch", "transformers", "onnx"):
            pytest.importorskip(mod)
        export_onnx(snap, str(target / "onnx" / "model.onnx"))
    assert not (target / "model.safetensors").exists()
    return str(target)


@pytest.fixture(scope="module")
def embedder(onnx_dir):
    return OnnxEmbedder(onnx_dir)


@pytest.fixture(scope="module")
def corpus():
    with open(os.path.join(DATA_DIR, "passages_candidate.json"), encoding="utf-8") as f:
        passages = json.load(f)
    matrix = np.load(os.path.join(DATA_DIR, "dense_embeddings_candidate.npy"))
    with open(os.path.join(DATA_DIR, "dense_embeddings_meta.json"), encoding="utf-8") as f:
        assert json.load(f)["passage_ids"] == [p["passage_id"] for p in passages]
    # Texto con el que se genero la matriz versionada: encabezado y texto separados por un espacio.
    texts = [f"{' / '.join(p.get('heading_path') or [])} {p.get('text_original', '')}".strip() for p in passages]
    return texts, matrix


@pytest.fixture(scope="module")
def torch_model():
    st = pytest.importorskip("sentence_transformers")
    snap = _snapshot()
    return st.SentenceTransformer(snap, local_files_only=True)


def _top_k(matrix, vector):
    return list(np.argsort(matrix @ vector)[::-1][:TOP_K])


# ------------------------------------------------------------------ equivalencia
def test_corpus_vectors_match_precomputed_matrix(embedder, corpus):
    texts, matrix = corpus
    cos = (embedder.encode(texts, normalize_embeddings=True) * matrix).sum(axis=1)
    assert cos.mean() >= COS_MIN
    assert cos.min() >= COS_MIN, int(np.argmin(cos))


def test_query_vectors_match_pytorch(embedder, torch_model):
    onnx_vecs = embedder.encode(QUERIES, normalize_embeddings=True)
    torch_vecs = torch_model.encode(QUERIES, normalize_embeddings=True)
    cos = (onnx_vecs * torch_vecs).sum(axis=1)
    assert cos.mean() >= COS_MIN
    assert cos.min() >= COS_MIN, QUERIES[int(np.argmin(cos))]


def test_dense_top_k_is_identical_to_pytorch(embedder, torch_model, corpus):
    _, matrix = corpus
    for query in QUERIES:
        assert _top_k(matrix, embedder.encode(query, normalize_embeddings=True)) == \
            _top_k(matrix, torch_model.encode(query, normalize_embeddings=True)), query


def test_full_retrieval_is_identical_with_either_backend(embedder, monkeypatch):
    monkeypatch.setenv("RRE_DENSE_BACKEND", "torch")
    from rre_engine import ReasoningRetrievalEngine
    rre = ReasoningRetrievalEngine(enable_ood_detector=True)
    assert rre.dense_backend == "torch"

    def run():
        out = []
        for query in QUERIES:
            res = rre.retrieve(query)
            out.append((res.get("status"), res.get("reason"), [e.get("passage_id") for e in res.get("evidence", [])]))
        return out

    with_torch = run()
    rre.dense_model = embedder
    rre.ood_detector.dense_model = embedder
    assert run() == with_torch


def test_tokenization_matches_transformers(embedder, corpus):
    transformers = pytest.importorskip("transformers")
    reference = transformers.AutoTokenizer.from_pretrained(_snapshot(), local_files_only=True)
    texts = QUERIES + corpus[0][:60]
    for text in texts:
        expected = reference(text, truncation=True, max_length=embedder.max_seq_length)["input_ids"]
        assert embedder.tokenizer.encode(text).ids == expected, text[:60]


# ------------------------------------------------------------------ interfaz
def test_encode_interface_matches_sentence_transformers(embedder):
    assert embedder.get_sentence_embedding_dimension() == 384
    one = embedder.encode("golden score", normalize_embeddings=True)
    many = embedder.encode(["golden score", "osaekomi"], normalize_embeddings=True)
    assert one.shape == (384,) and one.dtype == np.float32
    assert many.shape == (2, 384) and np.allclose(many[0], one, atol=1e-6)
    assert np.isclose(np.linalg.norm(one), 1.0, atol=1e-5)
    # Como el pipeline original termina en Normalize, el vector sale normalizado aunque no se pida.
    assert np.isclose(np.linalg.norm(embedder.encode("golden score")), 1.0, atol=1e-5)
    assert embedder.encode([]).shape == (0, 384)


# ------------------------------------------------------------------ seleccion de backend en RRE
def test_rre_uses_onnx_when_the_snapshot_has_it(onnx_dir, monkeypatch):
    monkeypatch.setenv("RRE_MODEL_PATH", onnx_dir)
    monkeypatch.delenv("RRE_DENSE_BACKEND", raising=False)
    from rre_engine import ReasoningRetrievalEngine
    rre = ReasoningRetrievalEngine(enable_ood_detector=True)
    assert rre.dense_backend == "onnx" and isinstance(rre.dense_model, OnnxEmbedder)
    assert rre.operating_mode == "HYBRID"
    assert rre.ood_detector.dense_model is rre.dense_model


def test_onnx_backend_does_not_import_torch(onnx_dir):
    code = (
        "import sys; sys.path[:0] = ['src', '.']\n"
        "from rre_engine import ReasoningRetrievalEngine\n"
        "r = ReasoningRetrievalEngine(enable_ood_detector=True)\n"
        "r.retrieve('tiempo de combate y duracion golden score')\n"
        "print(r.dense_backend, r.operating_mode, 'torch' in sys.modules, 'sentence_transformers' in sys.modules)\n"
    )
    env = dict(os.environ, RRE_MODEL_PATH=onnx_dir, RRE_DENSE_BACKEND="onnx", PYTHONIOENCODING="utf-8")
    out = subprocess.run([sys.executable, "-c", code], cwd=ROOT, env=env, capture_output=True, text=True,
                         encoding="utf-8", timeout=300)
    assert out.returncode == 0, out.stderr[-2000:]
    assert out.stdout.strip().splitlines()[-1] == "onnx HYBRID False False"


def test_onnx_request_falls_back_to_torch_without_onnx_file(tmp_path, monkeypatch):
    pytest.importorskip("sentence_transformers")
    snap = _snapshot()
    monkeypatch.setenv("RRE_MODEL_PATH", snap)
    monkeypatch.setenv("RRE_DENSE_BACKEND", "onnx")
    monkeypatch.setattr("rre_engine.glob.glob", lambda pattern: [])
    if find_onnx_model(snap):
        pytest.skip("El snapshot local ya trae model.onnx")
    from rre_engine import ReasoningRetrievalEngine
    rre = ReasoningRetrievalEngine()
    assert rre.dense_backend == "torch" and rre.operating_mode == "HYBRID"
    assert "model.onnx" in rre.dense_backend_note


def test_invalid_backend_is_rejected(monkeypatch):
    monkeypatch.setenv("RRE_DENSE_BACKEND", "tensorflow")
    from rre_engine import ReasoningRetrievalEngine
    with pytest.raises(ValueError, match="RRE_DENSE_BACKEND"):
        ReasoningRetrievalEngine()
