"""Mision 10: imagen de produccion sin torch/sentence-transformers/scipy/scikit-learn y exportacion de model.onnx."""
import ast
import glob
import json
import os
import re
import shutil
import subprocess
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
for _p in (ROOT, os.path.join(ROOT, "scripts")):
    if _p not in sys.path:
        sys.path.insert(0, _p)

HEAVY = ("torch", "sentence_transformers", "transformers", "scipy", "sklearn")
HEAVY_DISTS = {"torch", "sentence-transformers", "transformers", "scipy", "scikit-learn"}
# Nombre de importacion -> distribucion de requirements-prod.txt
IMPORT_TO_DIST = {"dotenv": "python-dotenv", "numpy": "numpy", "pydantic": "pydantic", "pypdf": "pypdf",
                  "streamlit": "streamlit", "onnxruntime": "onnxruntime", "tokenizers": "tokenizers"}
# Unicas importaciones diferidas de paquetes pesados permitidas en codigo activo (nunca en el camino de ONNX).
ALLOWED_LAZY_HEAVY = {("src/onnx_embedder.py", "torch"), ("src/onnx_embedder.py", "transformers"),
                      ("src/rre_engine.py", "sentence_transformers")}
SNAPSHOT_FILES = ("config.json", "modules.json", "sentence_bert_config.json", "tokenizer.json", "tokenizer_config.json",
                  "special_tokens_map.json", "vocab.txt", os.path.join("1_Pooling", "config.json"))


def _requirements(name):
    out = set()
    with open(os.path.join(ROOT, name), encoding="utf-8") as f:
        for line in f:
            line = line.split("#")[0].strip()
            if line:
                out.add(re.split(r"[<>=!~\[; ]", line, 1)[0].lower())
    return out


def _runtime_files():
    files = [os.path.join(ROOT, "app.py")]
    for path in sorted(glob.glob(os.path.join(ROOT, "src", "*.py"))):
        files.append(path)
    return files


def _third_party_imports(path):
    """(modulo, en_nivel_de_modulo) de cada importacion de terceros del archivo."""
    local = {os.path.splitext(f)[0] for f in os.listdir(os.path.join(ROOT, "src"))} | {"src", "app"}
    tree = ast.parse(open(path, encoding="utf-8").read())
    lazy_nodes = {id(n) for fn in ast.walk(tree) if isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef))
                  for n in ast.walk(fn)}
    out = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names = [a.name for a in node.names]
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            names = [node.module]
        else:
            continue
        for name in names:
            top = name.split(".")[0]
            if top not in sys.stdlib_module_names and top not in local:
                out.append((top, id(node) not in lazy_nodes))
    return out


# ------------------------------------------------------------------ requirements y empaquetado
def test_prod_requirements_exclude_heavy_packages():
    prod = _requirements("requirements-prod.txt")
    assert not prod & HEAVY_DISTS
    assert {"onnxruntime", "tokenizers"} <= prod
    dev = _requirements("requirements-dev.txt")  # M16: dev = -r prod + herramientas
    assert {"onnxruntime", "tokenizers", "onnx"} <= prod | dev
    assert {"pytest", "torch", "sentence-transformers", "onnx", "playwright"} <= dev
    assert not dev & (prod - {"-r"})
    assert all("==" in line for line in open(os.path.join(ROOT, "requirements-prod.txt"), encoding="utf-8")
               if line.strip() and not line.startswith("#"))


def test_module_level_imports_are_covered_by_prod_requirements():
    prod = _requirements("requirements-prod.txt")
    missing, lazy_heavy = [], set()
    for path in _runtime_files():
        rel = os.path.relpath(path, ROOT).replace(os.sep, "/")
        for module, module_level in _third_party_imports(path):
            if module in HEAVY:
                assert not module_level, f"{rel} importa {module} al cargar el modulo"
                lazy_heavy.add((rel, module))
            elif IMPORT_TO_DIST.get(module) not in prod:
                missing.append((rel, module))
    assert not missing, missing
    assert lazy_heavy <= ALLOWED_LAZY_HEAVY, lazy_heavy - ALLOWED_LAZY_HEAVY


def test_dockerfile_and_compose_use_the_light_image():
    with open(os.path.join(ROOT, "Dockerfile"), encoding="utf-8") as f:
        dockerfile = f.read()
    assert "ARG REQUIREMENTS=requirements-prod.txt" in dockerfile
    assert "pip install --no-cache-dir -r ${REQUIREMENTS}" in dockerfile
    assert "COPY requirements-prod.txt ${REQUIREMENTS} ./" in dockerfile  # M15/M16: solo los manifiestos necesarios
    assert "USER appuser" in dockerfile and "HEALTHCHECK" in dockerfile and "graphviz \\" not in dockerfile
    assert re.search(r"ENV RRE_DENSE_BACKEND=auto\b", dockerfile)
    with open(os.path.join(ROOT, "docker-compose.yml"), encoding="utf-8") as f:
        compose = f.read()
    assert re.search(r'^\s+RRE_DENSE_BACKEND: "auto"', compose, re.M)
    assert re.search(r'^\s+RRE_UNIT_RETRIEVAL: "0"', compose, re.M)
    assert "hf_cache:/home/appuser/.cache/huggingface" in compose
    assert "./data:/app/data" in compose and ".:/app" not in compose and "mem_limit:" in compose
    assert not re.search(r"^version:", compose, re.M)


# ------------------------------------------------------------------ exportacion de model.onnx
def _snapshot():
    pattern = os.path.expanduser("~/.cache/huggingface/hub/models--sentence-transformers--all-MiniLM-L6-v2/snapshots/*")
    for path in sorted(glob.glob(pattern), reverse=True):
        if os.path.isfile(os.path.join(path, "modules.json")):
            return path
    return None


def test_export_is_atomic_and_rejects_a_non_equivalent_model(tmp_path, monkeypatch):
    import export_onnx_snapshot as exp
    target = tmp_path / "onnx" / "model.onnx"

    def fake_export(snapshot, output):
        os.makedirs(os.path.dirname(output), exist_ok=True)
        open(output, "wb").write(b"onnx")
        return output

    monkeypatch.setattr(exp, "find_snapshot", lambda explicit=None: str(tmp_path))
    monkeypatch.setattr(exp, "export_onnx", fake_export)
    monkeypatch.setattr(exp, "verify", lambda *a: (0.99, 0.995))
    assert exp.main(["--output", str(target), "--corpus", ""]) == 1
    assert not target.exists() and not os.path.exists(str(target) + ".tmp")

    monkeypatch.setattr(exp, "verify", lambda *a: (0.99999, 1.0))
    assert exp.main(["--output", str(target), "--corpus", ""]) == 0
    assert target.read_bytes() == b"onnx" and not os.path.exists(str(target) + ".tmp")

    monkeypatch.setattr(exp, "export_onnx", lambda *a: pytest.fail("no debe re-exportar si ya existe"))
    assert exp.main(["--output", str(target), "--corpus", ""]) == 0


@pytest.fixture(scope="module")
def onnx_snapshot(tmp_path_factory):
    """Snapshot ligero (sin pesos PyTorch) con onnx/model.onnx generado por scripts/export_onnx_snapshot.py."""
    for mod in ("torch", "transformers", "onnx", "onnxruntime", "tokenizers", "sentence_transformers"):
        pytest.importorskip(mod)
    snap = _snapshot()
    if snap is None:
        pytest.skip("No hay snapshot local de all-MiniLM-L6-v2")
    import export_onnx_snapshot as exp
    target = tmp_path_factory.mktemp("prod_snapshot")
    for rel in SNAPSHOT_FILES:
        if os.path.isfile(os.path.join(snap, rel)):
            os.makedirs(os.path.dirname(os.path.join(target, rel)), exist_ok=True)
            shutil.copy(os.path.join(snap, rel), os.path.join(target, rel))
    assert exp.main(["--snapshot", snap, "--output", str(target / "onnx" / "model.onnx"), "--corpus", ""]) == 0
    assert not (target / "model.safetensors").exists()
    return str(target)


_BLOCKED_RUNTIME = r"""
import importlib.abc, json, os, sys
HEAVY = {heavy!r}
class Block(importlib.abc.MetaPathFinder):
    def find_spec(self, name, path=None, target=None):
        if name.split(".")[0] in HEAVY:
            raise ImportError("bloqueado en la imagen de produccion: " + name)
sys.meta_path.insert(0, Block())
sys.path[:0] = [os.path.join(os.getcwd(), "src"), os.getcwd()]
from llm_provider import MultiProviderLLMManager
from rag_engine import RagEngine
engine = RagEngine(os.getcwd(), llm_manager=MultiProviderLLMManager(gemini_api_key=None, groq_api_key=None))
res = engine.query("head diving hansoku-make")
from streamlit.testing.v1 import AppTest
app = AppTest.from_file("app.py", default_timeout=300).run()
print("RESULT " + json.dumps({{
    "backend": engine.rre.dense_backend, "mode": engine.rre.operating_mode, "unit_index": engine.rre.unit_index is None,
    "retrieved": len(res["retrieved_kuns"]), "app_exceptions": [str(e.value)[:300] for e in app.exception],
    "heavy_loaded": sorted(m for m in sys.modules if m.split(".")[0] in HEAVY)}}))
"""


def test_app_runs_with_onnx_and_without_heavy_packages(onnx_snapshot):
    pytest.importorskip("streamlit")
    env = dict(os.environ, RRE_MODEL_PATH=onnx_snapshot, RRE_DENSE_BACKEND="auto", RRE_UNIT_RETRIEVAL="0",
               PYTHONIOENCODING="utf-8", GEMINI_API_KEY="", GOOGLE_API_KEY="", GROQ_API_KEY="")
    out = subprocess.run([sys.executable, "-c", _BLOCKED_RUNTIME.format(heavy=set(HEAVY))], cwd=ROOT, env=env,
                         capture_output=True, text=True, encoding="utf-8", timeout=600)
    assert out.returncode == 0, out.stderr[-3000:]
    line = next(l for l in out.stdout.splitlines() if l.startswith("RESULT "))
    result = json.loads(line[len("RESULT "):])
    assert result == {"backend": "onnx", "mode": "HYBRID", "unit_index": True, "retrieved": result["retrieved"],
                      "app_exceptions": [], "heavy_loaded": []}
    assert result["retrieved"] > 0
