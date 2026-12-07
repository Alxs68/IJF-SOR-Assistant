"""Manifiesto multifuente del corpus y verificacion criptografica de sus documentos (capa 1: Datos y Corpus).

config/corpus_manifest.json declara los PDF oficiales del corpus, su huella SHA-256 y su nivel de autoridad
(1 = norma primaria, 2 = guia interpretativa oficial, 3 = reglamento complementario).

- load_manifest() lee y valida la estructura (ids unicos, un solo documento de nivel 1, huellas de 64 hex).
- verify_manifest() recalcula la huella de cada PDF en disco (lectura por bloques, sin cargarlo entero en RAM).
- verify_at_startup() se ejecuta una vez por proceso (lo llama DataContext). Por defecto informa y no detiene la
  aplicacion; con CORPUS_MANIFEST_STRICT=1 una huella distinta o un PDF ausente lanza CorpusIntegrityError.
  CORPUS_MANIFEST_VERIFY=0 desactiva la comprobacion.

Gobierno de roles (M10b, esquema 1.1):
- 'authority_levels' es la TABLA UNICA de roles: por nivel, el rol documental (NORMA_PRIMARIA,
  DOCTRINA_INTERPRETATIVA, REGLAMENTO_COMPLEMENTARIO), la autoridad equivalente del catalogo (DocumentAuthority),
  el rol de evidencia y si es decisorio y citable. role_table() / level_role() la exponen; ningun otro modulo debe
  repetirla.
- Cada documento declara 'catalog_id' (su fila oficial en docs/registro_documental_multifuente_ijf.csv) y
  'mirror_catalog_ids' (copias espejo del catalogo, p. ej. Markdown KUN-*, que el PDF oficial sustituye).
  catalog_links() devuelve ese mapa; DocumentValidator lo aplica (normaliza autoridades y retira las copias espejo).
- El esquema 1.0 (sin tabla ni enlaces) sigue siendo valido: role_table() devuelve {} y catalog_links() {}.
"""

import hashlib
import json
import os
import re
import sys
import threading
from typing import Any, Dict, List, Optional, Tuple

sys.modules.setdefault("corpus_manifest", sys.modules[__name__])
sys.modules.setdefault("src.corpus_manifest", sys.modules[__name__])

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
MANIFEST_REL = os.path.join("config", "corpus_manifest.json")
AUTHORITY_LEVELS = (1, 2, 3)
STATUS_OK = "OK"
STATUS_MISMATCH = "MISMATCH"
STATUS_MISSING = "MISSING"
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
_READ_BLOCK = 1 << 20
ROLE_FIELDS = ("role", "catalog_authority", "evidence_role", "decisive", "citable")


class CorpusIntegrityError(RuntimeError):
    """El manifiesto no es valido o un documento no coincide con su huella."""


def manifest_path(root: Optional[str] = None) -> str:
    return os.path.join(root or PROJECT_ROOT, MANIFEST_REL)


def _schema_at_least(manifest: Dict[str, Any], version: Tuple[int, int]) -> bool:
    try:
        parts = tuple(int(x) for x in str(manifest.get("schema_version", "1.0")).split(".")[:2])
    except ValueError:
        return False
    return parts >= version


def _validate_role_table(manifest: Dict[str, Any]) -> List[str]:
    """Errores de la tabla unica de roles (authority_levels). Obligatoria desde el esquema 1.1."""
    table = manifest.get("authority_levels")
    if not isinstance(table, dict) or not all(isinstance(v, dict) for v in table.values()):
        return ["authority_levels debe declarar la tabla de roles (esquema 1.1)"]
    errors: List[str] = []
    if sorted(table) != [str(lvl) for lvl in AUTHORITY_LEVELS]:
        errors.append("authority_levels debe declarar exactamente los niveles 1, 2 y 3")
    roles = []
    for key, entry in sorted(table.items()):
        for field in ROLE_FIELDS:
            if field not in entry:
                errors.append(f"authority_levels[{key}]: falta {field}")
        for field in ("decisive", "citable"):
            if field in entry and not isinstance(entry[field], bool):
                errors.append(f"authority_levels[{key}].{field} debe ser booleano")
        roles.append(entry.get("role"))
    if len(set(roles)) != len(roles):
        errors.append("authority_levels: cada nivel debe tener un rol distinto")
    decisive = [k for k, e in table.items() if e.get("decisive") is True]
    if decisive != ["1"]:
        errors.append(f"authority_levels: solo el nivel 1 puede ser decisorio (decisorios: {decisive})")
    return errors


def validate_manifest(manifest: Dict[str, Any]) -> List[str]:
    """Errores de estructura del manifiesto (lista vacia si es valido)."""
    errors: List[str] = []
    docs = manifest.get("documents")
    if not isinstance(docs, list) or not docs:
        return ["el manifiesto no declara documentos"]
    governed = _schema_at_least(manifest, (1, 1))
    table: Dict[str, Any] = {}
    if governed:
        role_errors = _validate_role_table(manifest)
        errors.extend(role_errors)
        table = manifest.get("authority_levels") if not role_errors else {}
    catalog_owner: Dict[str, str] = {}
    seen = set()
    for i, doc in enumerate(docs):
        did = doc.get("doc_id")
        if not did:
            errors.append(f"documento {i}: sin doc_id")
            continue
        if did in seen:
            errors.append(f"{did}: doc_id duplicado")
        seen.add(did)
        if doc.get("authority_level") not in AUTHORITY_LEVELS:
            errors.append(f"{did}: authority_level debe ser 1, 2 o 3")
        if not _SHA256_RE.match(str(doc.get("sha256", "")).lower()):
            errors.append(f"{did}: sha256 no valido")
        if not doc.get("path"):
            errors.append(f"{did}: sin path")
        if governed:
            expected = (table.get(str(doc.get("authority_level"))) or {}).get("role")
            if expected and doc.get("role") != expected:
                errors.append(f"{did}: role {doc.get('role')!r} no corresponde al nivel "
                              f"{doc.get('authority_level')} ({expected})")
            mirrors = doc.get("mirror_catalog_ids", [])
            if not isinstance(mirrors, list):
                errors.append(f"{did}: mirror_catalog_ids debe ser una lista")
                mirrors = []
            for cid in ([doc["catalog_id"]] if doc.get("catalog_id") else []) + mirrors:
                if cid in catalog_owner:
                    errors.append(f"{cid}: enlazado a {catalog_owner[cid]} y a {did}")
                catalog_owner[cid] = did
    primary = [d.get("doc_id") for d in docs if d.get("authority_level") == 1]
    if len(primary) != 1:
        errors.append(f"debe haber exactamente un documento de nivel 1 (hay {len(primary)})")
    return errors


def load_manifest(path: Optional[str] = None) -> Dict[str, Any]:
    """Manifiesto validado. Lanza CorpusIntegrityError si la estructura no es valida."""
    path = path or manifest_path()
    with open(path, "r", encoding="utf-8") as fh:
        manifest = json.load(fh)
    errors = validate_manifest(manifest)
    if errors:
        raise CorpusIntegrityError("manifiesto no valido: " + "; ".join(errors))
    return manifest


def sha256_file(path: str) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        for block in iter(lambda: fh.read(_READ_BLOCK), b""):
            digest.update(block)
    return digest.hexdigest()


def document_path(doc: Dict[str, Any], root: Optional[str] = None) -> str:
    return os.path.join(root or PROJECT_ROOT, *doc["path"].split("/"))


def verify_document(doc: Dict[str, Any], root: Optional[str] = None) -> Dict[str, Any]:
    path = document_path(doc, root)
    expected = doc["sha256"].lower()
    if not os.path.isfile(path):
        return {"doc_id": doc["doc_id"], "status": STATUS_MISSING, "expected": expected, "actual": None}
    actual = sha256_file(path)
    status = STATUS_OK if actual == expected else STATUS_MISMATCH
    return {"doc_id": doc["doc_id"], "status": status, "expected": expected, "actual": actual}


def verify_manifest(manifest: Optional[Dict[str, Any]] = None, root: Optional[str] = None) -> Dict[str, Any]:
    """Informe de verificacion: ok solo si todos los documentos existen y coinciden con su huella."""
    manifest = manifest if manifest is not None else load_manifest(manifest_path(root))
    results = [verify_document(doc, root) for doc in manifest["documents"]]
    return {"ok": all(r["status"] == STATUS_OK for r in results), "documents": results}


def primary_document(manifest: Dict[str, Any]) -> Dict[str, Any]:
    return next(d for d in manifest["documents"] if d["authority_level"] == 1)


def documents_by_id(manifest: Optional[Dict[str, Any]] = None) -> Dict[str, Dict[str, Any]]:
    manifest = manifest if manifest is not None else load_manifest()
    return {d["doc_id"]: d for d in manifest["documents"]}


# ---------------------------------------------------------------------------- gobierno de roles (M10b)
def role_table(manifest: Optional[Dict[str, Any]] = None) -> Dict[int, Dict[str, Any]]:
    """Tabla unica de roles {nivel: {role, label, catalog_authority, evidence_role, decisive, citable}}.
    Vacia con el esquema 1.0."""
    manifest = manifest if manifest is not None else load_manifest()
    table = manifest.get("authority_levels") or {}
    if not _schema_at_least(manifest, (1, 1)):
        return {}
    return {int(level): dict(entry, authority_level=int(level)) for level, entry in table.items()}


def level_role(level: Any, manifest: Optional[Dict[str, Any]] = None) -> Optional[Dict[str, Any]]:
    """Entrada de la tabla de roles para un nivel de autoridad (None si no existe)."""
    try:
        return role_table(manifest).get(int(level))
    except (TypeError, ValueError):
        return None


def catalog_links(manifest: Optional[Dict[str, Any]] = None) -> Dict[str, Dict[str, Any]]:
    """{catalog_id: enlace} de las filas del catalogo que corresponden a un documento del manifiesto.
    link = OFFICIAL (fila del PDF oficial) o MIRROR (copia espejo sustituida por el PDF oficial)."""
    manifest = manifest if manifest is not None else load_manifest()
    table = role_table(manifest)
    out: Dict[str, Dict[str, Any]] = {}
    for doc in manifest["documents"]:
        entry = table.get(doc["authority_level"]) or {}
        base = {"doc_id": doc["doc_id"], "authority_level": doc["authority_level"], "role": entry.get("role"),
                "catalog_authority": entry.get("catalog_authority"), "evidence_role": entry.get("evidence_role"),
                "sha256": doc["sha256"].lower()}
        if doc.get("catalog_id"):
            out[doc["catalog_id"]] = dict(base, link="OFFICIAL")
        for cid in doc.get("mirror_catalog_ids") or []:
            out[cid] = dict(base, link="MIRROR")
    return out


def _active_source_sha256() -> Optional[str]:
    try:
        from corpus_config import get_active_corpus_config
    except ImportError:
        try:
            from src.corpus_config import get_active_corpus_config
        except ImportError:
            return None
    return str(get_active_corpus_config().get("source_sha256", "")).lower() or None


def _flag(name: str, default: str) -> bool:
    return os.environ.get(name, default).strip().lower() not in ("0", "false", "no", "off", "")


_startup_lock = threading.Lock()
_startup_report: Optional[Dict[str, Any]] = None


def verify_at_startup(force: bool = False, root: Optional[str] = None) -> Dict[str, Any]:
    """Verifica el manifiesto una vez por proceso y devuelve el informe (cacheado salvo force=True)."""
    global _startup_report
    with _startup_lock:
        if _startup_report is not None and not force:
            return _startup_report
        strict = _flag("CORPUS_MANIFEST_STRICT", "0")
        if not _flag("CORPUS_MANIFEST_VERIFY", "1"):
            report = {"ok": True, "skipped": True, "documents": []}
        else:
            report = _run_startup_verification(root)
        _startup_report = report
    if not report["ok"]:
        problems = report.get("error") or ", ".join(
            f"{r['doc_id']}={r['status']}" for r in report["documents"] if r["status"] != STATUS_OK)
        print(f"[LOG] [MANIFEST] Verificacion del corpus FALLIDA: {problems}")
        if strict:
            raise CorpusIntegrityError("verificacion del corpus fallida: " + problems)
    elif not report.get("skipped"):
        print(f"[LOG] [MANIFEST] {len(report['documents'])} documentos verificados (SHA-256 OK).")
    return report


def _run_startup_verification(root: Optional[str]) -> Dict[str, Any]:
    path = manifest_path(root)
    if not os.path.isfile(path):
        return {"ok": False, "error": f"manifiesto ausente ({MANIFEST_REL})", "documents": []}
    try:
        manifest = load_manifest(path)
    except (CorpusIntegrityError, ValueError) as exc:
        return {"ok": False, "error": str(exc), "documents": []}
    report = verify_manifest(manifest, root)
    active = _active_source_sha256()
    primary = primary_document(manifest)
    if active and active != primary["sha256"].lower():
        report["ok"] = False
        report["error"] = (f"{primary['doc_id']}: la huella del manifiesto no coincide con la edicion activa "
                           f"de corpus_config")
    return report


def reset_startup_cache() -> None:
    """Olvida la verificacion cacheada (pruebas)."""
    global _startup_report
    with _startup_lock:
        _startup_report = None
