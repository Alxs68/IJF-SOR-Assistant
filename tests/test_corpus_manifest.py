"""M9a - Manifiesto multifuente y verificacion SHA-256 (offline: sin LLM ni red)."""
import copy
import hashlib
import json
import os
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "src"))
import corpus_manifest as cm  # noqa: E402

DOC_IDS_LEVEL3 = {"ATHLETE_ELIGIBILITY", "CODE_OF_ETHICS_2023_02_27", "DISCIPLINARY_CODE_2023_05_04",
                  "GOVERNANCE_POLICIES", "LA28_QUALIFICATION_FAQ_2026_06_12", "LA28_QUALIFICATION_SYSTEM_2026_05_12"}


@pytest.fixture(autouse=True)
def _reset_cache(monkeypatch):
    monkeypatch.delenv("CORPUS_MANIFEST_STRICT", raising=False)
    monkeypatch.delenv("CORPUS_MANIFEST_VERIFY", raising=False)
    cm.reset_startup_cache()
    yield
    cm.reset_startup_cache()


def _tmp_corpus(tmp_path, docs):
    """Corpus de prueba: cada doc es (doc_id, nivel, bytes). Devuelve (root, manifest)."""
    entries = []
    for did, level, data in docs:
        rel = f"data/raw/{did}.pdf"
        path = tmp_path / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        entries.append({"doc_id": did, "title": did, "authority_level": level, "path": rel,
                        "sha256": hashlib.sha256(data).hexdigest()})
    manifest = {"schema_version": "1.0", "documents": entries}
    (tmp_path / "config").mkdir(exist_ok=True)
    (tmp_path / "config" / "corpus_manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    return str(tmp_path), manifest


def test_real_manifest_declares_eight_documents_with_authority_hierarchy():
    manifest = cm.load_manifest()
    levels = {d["doc_id"]: d["authority_level"] for d in manifest["documents"]}
    assert len(levels) == 8
    assert levels["SOR_2026_08_14"] == 1
    assert levels["EXPLANATORY_GUIDE"] == 2
    assert {d for d, lvl in levels.items() if lvl == 3} == DOC_IDS_LEVEL3
    for doc in manifest["documents"]:
        assert doc["path"].startswith("data/raw/") and doc["path"].endswith(".pdf")
        assert doc["badge"]["label"] and doc["aliases"]


def test_primary_document_matches_active_corpus_edition():
    from corpus_config import get_active_corpus_config
    primary = cm.primary_document(cm.load_manifest())
    assert primary["sha256"] == get_active_corpus_config()["source_sha256"].lower()


def test_real_pdfs_match_their_sha256():
    manifest = cm.load_manifest()
    missing = [d["doc_id"] for d in manifest["documents"] if not os.path.isfile(cm.document_path(d))]
    if missing:
        pytest.skip(f"PDF ausentes en esta copia: {missing}")
    report = cm.verify_manifest(manifest)
    assert report["ok"], report


def test_sha256_file_reads_in_blocks(tmp_path):
    data = os.urandom(3 * 1024 * 1024 + 17)
    path = tmp_path / "x.bin"
    path.write_bytes(data)
    assert cm.sha256_file(str(path)) == hashlib.sha256(data).hexdigest()


def test_verify_detects_mismatch_and_missing(tmp_path):
    root, manifest = _tmp_corpus(tmp_path, [("A", 1, b"alpha"), ("B", 3, b"beta"), ("C", 3, b"gamma")])
    (tmp_path / "data/raw/B.pdf").write_bytes(b"beta-modified")
    os.remove(tmp_path / "data/raw/C.pdf")
    report = cm.verify_manifest(manifest, root)
    status = {r["doc_id"]: r["status"] for r in report["documents"]}
    assert status == {"A": cm.STATUS_OK, "B": cm.STATUS_MISMATCH, "C": cm.STATUS_MISSING}
    assert report["ok"] is False


@pytest.mark.parametrize("mutate,fragment", [
    (lambda m: m["documents"].append(copy.deepcopy(m["documents"][0])), "duplicado"),
    (lambda m: m["documents"][1].update(authority_level=1), "exactamente un documento de nivel 1"),
    (lambda m: m["documents"][0].update(sha256="xyz"), "sha256 no valido"),
    (lambda m: m["documents"][1].update(authority_level=4), "authority_level"),
    (lambda m: m.update(documents=[]), "no declara documentos"),
])
def test_validate_manifest_rejects_bad_structure(tmp_path, mutate, fragment):
    _, manifest = _tmp_corpus(tmp_path, [("A", 1, b"a"), ("B", 2, b"b")])
    mutate(manifest)
    errors = cm.validate_manifest(manifest)
    assert any(fragment in e for e in errors), errors


def test_startup_verification_is_informative_by_default_and_blocking_when_strict(tmp_path, monkeypatch, capsys):
    root, _ = _tmp_corpus(tmp_path, [("A", 1, b"alpha"), ("B", 3, b"beta")])
    (tmp_path / "data/raw/B.pdf").write_bytes(b"tampered")
    monkeypatch.setattr(cm, "_active_source_sha256", lambda: None)
    report = cm.verify_at_startup(force=True, root=root)
    assert report["ok"] is False
    assert "B=MISMATCH" in capsys.readouterr().out
    monkeypatch.setenv("CORPUS_MANIFEST_STRICT", "1")
    with pytest.raises(cm.CorpusIntegrityError):
        cm.verify_at_startup(force=True, root=root)


def test_startup_verification_flags_primary_not_matching_active_edition(tmp_path, monkeypatch):
    root, _ = _tmp_corpus(tmp_path, [("A", 1, b"alpha")])
    monkeypatch.setattr(cm, "_active_source_sha256", lambda: "0" * 64)
    report = cm.verify_at_startup(force=True, root=root)
    assert report["ok"] is False and "corpus_config" in report["error"]


def test_startup_verification_runs_once_and_can_be_disabled(tmp_path, monkeypatch):
    root, _ = _tmp_corpus(tmp_path, [("A", 1, b"alpha")])
    monkeypatch.setattr(cm, "_active_source_sha256", lambda: None)
    calls = []
    real = cm.verify_manifest
    monkeypatch.setattr(cm, "verify_manifest", lambda *a, **k: calls.append(1) or real(*a, **k))
    first = cm.verify_at_startup(force=True, root=root)
    second = cm.verify_at_startup(root=root)
    assert first is second and first["ok"] and len(calls) == 1
    monkeypatch.setenv("CORPUS_MANIFEST_VERIFY", "0")
    assert cm.verify_at_startup(force=True, root=root)["skipped"] is True


def test_missing_manifest_is_reported(tmp_path, monkeypatch):
    monkeypatch.setattr(cm, "_active_source_sha256", lambda: None)
    report = cm.verify_at_startup(force=True, root=str(tmp_path))
    assert report["ok"] is False and "manifiesto ausente" in report["error"]


def test_data_context_runs_startup_verification(monkeypatch):
    import data_context
    calls = []
    monkeypatch.setattr(data_context, "_verify_corpus_manifest", lambda: calls.append(1))
    data_context.DataContext.clear_cache()
    from corpus_config import get_active_corpus_config
    cfg = get_active_corpus_config()
    passages = os.path.join(ROOT, cfg["passages_file"])
    if not os.path.isfile(passages):
        pytest.skip("corpus no disponible")
    data_context.DataContext(passages, os.path.join(ROOT, cfg["graph_file"]))
    assert calls == [1]
    data_context.DataContext.clear_cache()
