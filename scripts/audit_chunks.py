"""M9a - Auditoria de la capa Padre-Hijo (data/derived/parent_child_v1).

Comprueba, por documento del manifiesto:
1. Integridad: SHA-256 de cada PDF = manifiesto = build_meta.json.
2. Cobertura: cada linea de contenido de cada pagina (relectura del PDF) aparece en un hijo de esa pagina; 100 %
   de paginas utiles con hijos. Ademas, cobertura de tokens contra la extraccion cruda de la pagina (informativa).
3. Cero huerfanos: child.parent_id -> parent.chunk_id existe y lo lista; ningun padre sin hijos; ids unicos.
4. Cero truncados: padre = union exacta de sus hijos; cada hijo = parent.text[char_start:char_end]; huellas;
   ningun corte a mitad de frase entre hermanos; cada tabla en un unico hijo.
5. Herencia: hierarchy_path, sancion y authority_level del padre en cada hijo.
6. Indices: indices.json, bm25_index.json y (si existe) children.faiss alineados con children.jsonl.
7. Diagramas: paginas ilustradas e indexadas.

Uso: python scripts/audit_chunks.py [--dir data/derived/parent_child_v1] [--no-pdf] [--out informe.json]
Sale con codigo 1 si hay algun ERROR.
"""

import argparse
import json
import os
import re
import sys
from collections import Counter, defaultdict

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
for _p in (ROOT, os.path.join(ROOT, "src"), os.path.join(ROOT, "scripts")):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import corpus_manifest as cm  # noqa: E402
import build_parent_child_index as bpc  # noqa: E402

_TERMINAL = re.compile(r"[.!?;:)\]\"”’]$")
_WORD = re.compile(r"[a-z0-9]{3,}")
TOKEN_COVERAGE_WARN = 0.97


def _load_jsonl(path):
    with open(path, "r", encoding="utf-8") as fh:
        return [json.loads(line) for line in fh if line.strip()]


def _load_json(path):
    with open(path, "r", encoding="utf-8") as fh:
        return json.load(fh)


class Report:
    def __init__(self):
        self.errors, self.warnings = [], []

    def error(self, doc, check, detail):
        self.errors.append({"doc_id": doc, "check": check, "detail": detail})

    def warn(self, doc, check, detail):
        self.warnings.append({"doc_id": doc, "check": check, "detail": detail})


def check_structure(parents, children, rep):
    """Huerfanos, ids, truncados, herencia y tablas. Devuelve metricas por documento."""
    metrics = defaultdict(Counter)
    pids = Counter(p["chunk_id"] for p in parents)
    cids = Counter(c["chunk_id"] for c in children)
    for i, n in list(pids.items()) + list(cids.items()):
        if n > 1:
            rep.error(i.split("::")[0], "ids_unicos", f"{i} aparece {n} veces")
    by_parent = {p["chunk_id"]: p for p in parents}
    by_child = {c["chunk_id"]: c for c in children}
    for c in children:
        p = by_parent.get(c["parent_id"])
        if p is None:
            rep.error(c["doc_id"], "huerfano", f"{c['chunk_id']}: parent_id {c['parent_id']} no existe")
            metrics[c["doc_id"]]["orphans"] += 1
            continue
        if c["chunk_id"] not in p["child_ids"]:
            rep.error(c["doc_id"], "huerfano", f"{c['chunk_id']} no figura en child_ids de {p['chunk_id']}")
            metrics[c["doc_id"]]["orphans"] += 1
        if c["hierarchy_path"] != p["hierarchy_path"]:
            rep.error(c["doc_id"], "herencia", f"{c['chunk_id']}: hierarchy_path distinto del padre")
        if c["inherited_sanction"] != p["sanction"]:
            rep.error(c["doc_id"], "herencia", f"{c['chunk_id']}: sancion heredada distinta del padre")
        if c["authority_level"] != p["authority_level"] or c["doc_id"] != p["doc_id"]:
            rep.error(c["doc_id"], "herencia", f"{c['chunk_id']}: documento o autoridad distintos del padre")
        if p["text"][c["char_start"]:c["char_end"]] != c["text"]:
            rep.error(c["doc_id"], "truncado", f"{c['chunk_id']}: el texto no es el tramo declarado del padre")
            metrics[c["doc_id"]]["truncated"] += 1
        if bpc.sha256_text(c["text"]) != c["text_sha256"]:
            rep.error(c["doc_id"], "huella", f"{c['chunk_id']}: text_sha256 no coincide")
    for p in parents:
        did = p["doc_id"]
        metrics[did]["parents"] += 1
        kids = [by_child.get(i) for i in p["child_ids"]]
        if not kids:
            rep.error(did, "huerfano", f"{p['chunk_id']}: padre sin hijos")
            metrics[did]["childless_parents"] += 1
            continue
        if any(k is None for k in kids):
            rep.error(did, "huerfano", f"{p['chunk_id']}: child_ids apunta a hijos inexistentes")
            metrics[did]["orphans"] += 1
            continue
        metrics[did]["children"] += len(kids)
        if "\n".join(k["text"] for k in kids) != p["text"]:
            rep.error(did, "truncado", f"{p['chunk_id']}: el padre no es la union exacta de sus hijos")
            metrics[did]["truncated"] += 1
        if bpc.sha256_text(p["text"]) != p["text_sha256"]:
            rep.error(did, "huella", f"{p['chunk_id']}: text_sha256 no coincide")
        for a, b in zip(kids, kids[1:]):
            if not _TERMINAL.search(a["text"]) and b["text"][:1].islower():
                rep.error(did, "truncado", f"{a['chunk_id']} -> {b['chunk_id']}: corte a mitad de frase")
                metrics[did]["truncated"] += 1
    table_owner = Counter((c["doc_id"], t) for c in children for t in c.get("table_ids", []))
    for (did, t), n in table_owner.items():
        if n > 1:
            rep.error(did, "tabla_partida", f"la tabla {t} esta repartida en {n} hijos")
    table_parents = defaultdict(set)
    for p in parents:
        for t in p.get("table_ids", []):
            table_parents[(p["doc_id"], t)].add(p["chunk_id"])
    for (did, t), owners in table_parents.items():
        if len(owners) > 1:
            rep.error(did, "tabla_partida", f"tabla {t} repartida en {len(owners)} padres")
    return metrics


def check_coverage(manifest, parents, children, page_coverage, rep, read_pdfs=True):
    """Relee cada PDF y comprueba que toda linea de contenido esta en un hijo de su pagina."""
    out = {}
    children_by_page = defaultdict(list)
    for c in children:
        for pg in c["pages"]:
            children_by_page[(c["doc_id"], pg)].append(c["text"])
    parent_pages = defaultdict(set)
    for p in parents:
        parent_pages[p["doc_id"]].update(p["pages"])
    for doc in manifest["documents"]:
        did = doc["doc_id"]
        cov = page_coverage.get(did)
        if cov is None:
            rep.error(did, "cobertura", "documento sin chunks")
            continue
        useful = [pg for pg in cov if pg["status"] == "useful"]
        covered = [pg for pg in useful if children_by_page.get((did, pg["page"]))]
        for pg in useful:
            if not children_by_page.get((did, pg["page"])):
                rep.error(did, "cobertura", f"pagina util {pg['page']} sin hijos")
        illustrated = [pg["page"] for pg in cov if pg["diagram_count"]]
        m = {"pages": len(cov), "useful_pages": len(useful), "useful_pages_covered": len(covered),
             "useful_page_coverage_pct": round(100.0 * len(covered) / len(useful), 2) if useful else 100.0,
             "illustrated_pages": len(illustrated),
             "illustrated_pages_indexed": sum(1 for pg in illustrated if pg in parent_pages[did]),
             "non_useful_pages": {pg["page"]: pg["status"] for pg in cov if pg["status"] != "useful"}}
        if read_pdfs:
            pages = bpc.read_pdf(cm.document_path(doc))
            bpc.classify_pages(pages)
            total = missing = 0
            token_ratios = []
            for pg in pages:
                texts = children_by_page.get((did, pg["page"]), [])
                blob = "\n".join(texts)
                for ln in pg["lines"]:
                    if ln["kind"] != "content":
                        continue
                    total += 1
                    if ln["text"] not in blob:
                        missing += 1
                        rep.error(did, "cobertura", f"p.{pg['page']}: linea sin hijo: {ln['text'][:60]!r}")
                if pg["status"] == "useful":
                    raw = set(_WORD.findall(" ".join(ln["text"] for ln in pg["lines"]
                                                     if ln["kind"] == "content").lower()))
                    got = set(_WORD.findall(blob.lower()))
                    if raw:
                        token_ratios.append(len(raw & got) / len(raw))
            m["content_lines"] = total
            m["content_lines_missing"] = missing
            m["content_line_coverage_pct"] = round(100.0 * (total - missing) / total, 3) if total else 100.0
            m["token_coverage_min"] = round(min(token_ratios), 4) if token_ratios else 1.0
            if token_ratios and min(token_ratios) < TOKEN_COVERAGE_WARN:
                rep.warn(did, "cobertura_tokens", f"cobertura minima de tokens {min(token_ratios):.3f}")
        out[did] = m
    return out


def check_indices(base, parents, children, rep):
    idx = _load_json(os.path.join(base, "indices.json"))
    expected = {c["chunk_id"]: c["parent_id"] for c in children}
    if idx.get("child_to_parent") != expected:
        rep.error("*", "indices", "indices.json child_to_parent no coincide con children.jsonl")
    if idx.get("parent_children") != {p["chunk_id"]: p["child_ids"] for p in parents}:
        rep.error("*", "indices", "indices.json parent_children no coincide con parents.jsonl")
    bm25 = _load_json(os.path.join(base, "bm25_index.json"))
    if bm25.get("doc_ids") != [c["chunk_id"] for c in children] or len(bm25.get("doc_len", [])) != len(children):
        rep.error("*", "bm25", "bm25_index.json no esta alineado con children.jsonl")
    result = {"bm25_terms": len(bm25.get("df", {})), "bm25_docs": bm25.get("n_docs"), "faiss": None}
    faiss_path = os.path.join(base, "children.faiss")
    if os.path.isfile(faiss_path):
        meta = _load_json(os.path.join(base, "dense_meta.json"))
        try:
            import faiss
            n = faiss.read_index(faiss_path).ntotal
        except ImportError:
            n = meta.get("n")
        if n != len(children) or meta.get("doc_ids") != [c["chunk_id"] for c in children]:
            rep.error("*", "faiss", "children.faiss no esta alineado con children.jsonl")
        result["faiss"] = {"n": n, "dim": meta.get("dim"), "model": meta.get("model")}
    return result


def audit(base=None, manifest=None, read_pdfs=True):
    base = base or os.path.join(ROOT, bpc.OUT_REL)
    manifest = manifest if manifest is not None else cm.load_manifest()
    rep = Report()
    integrity = cm.verify_manifest(manifest)
    for r in integrity["documents"]:
        if r["status"] != cm.STATUS_OK:
            rep.error(r["doc_id"], "sha256", r["status"])
    meta = _load_json(os.path.join(base, "build_meta.json"))
    for doc in manifest["documents"]:
        built = meta.get("documents", {}).get(doc["doc_id"])
        if built is None:
            rep.error(doc["doc_id"], "build_meta", "documento del manifiesto no ingerido")
        elif built.lower() != doc["sha256"].lower():
            rep.error(doc["doc_id"], "build_meta", "los chunks proceden de otra version del PDF")
    parents = _load_jsonl(os.path.join(base, "parents.jsonl"))
    children = _load_jsonl(os.path.join(base, "children.jsonl"))
    levels = {d["doc_id"]: d["authority_level"] for d in manifest["documents"]}
    for p in parents:
        if levels.get(p["doc_id"]) != p["authority_level"]:
            rep.error(p["doc_id"], "autoridad", f"{p['chunk_id']}: authority_level distinto del manifiesto")
    structure = check_structure(parents, children, rep)
    coverage = check_coverage(manifest, parents, children, _load_json(os.path.join(base, "page_coverage.json")),
                              rep, read_pdfs=read_pdfs)
    indices = check_indices(base, parents, children, rep)
    per_doc = {}
    for doc in manifest["documents"]:
        did = doc["doc_id"]
        cs = [c for c in children if c["doc_id"] == did]
        refs = [r for c in cs for r in c["cross_references"]]
        per_doc[did] = dict(coverage.get(did, {}), authority_level=doc["authority_level"],
                            parents=structure[did]["parents"], children=structure[did]["children"],
                            orphans=structure[did]["orphans"], truncated=structure[did]["truncated"],
                            childless_parents=structure[did]["childless_parents"],
                            chunks_with_diagram=sum(1 for c in cs if c["has_diagram"]),
                            cross_references=len(refs),
                            cross_references_resolved=sum(1 for r in refs if r["resolution"] in
                                                          ("RESUELTA", "PREFIJO", "CONTENEDOR")),
                            cross_references_inferred_primary=sum(1 for r in refs
                                                                  if r["resolution"] == "INFERIDA_PRIMARIA"))
    return {"ok": not rep.errors, "documents": per_doc, "indices": indices,
            "errors": rep.errors, "warnings": rep.warnings,
            "totals": {"parents": len(parents), "children": len(children), "errors": len(rep.errors),
                       "warnings": len(rep.warnings)}}


def _print_table(result):
    cols = ("authority_level", "pages", "useful_pages", "useful_page_coverage_pct", "content_line_coverage_pct",
            "parents", "children", "orphans", "truncated", "illustrated_pages", "illustrated_pages_indexed")
    print("doc_id".ljust(38) + " ".join(c[:10].rjust(10) for c in cols))
    for did, m in result["documents"].items():
        print(did.ljust(38) + " ".join(str(m.get(c, "-")).rjust(10) for c in cols))
    print(f"\nerrores: {len(result['errors'])}  avisos: {len(result['warnings'])}  "
          f"padres: {result['totals']['parents']}  hijos: {result['totals']['children']}")
    for e in result["errors"][:30]:
        print("  ERROR", e)
    for w in result["warnings"][:15]:
        print("  AVISO", w)


def main(argv=None):
    ap = argparse.ArgumentParser(description="Auditoria de la capa Padre-Hijo")
    ap.add_argument("--dir", default=None, help="directorio de la capa (por defecto %s)" % bpc.OUT_REL)
    ap.add_argument("--no-pdf", action="store_true", help="no releer los PDF (sin cobertura por linea)")
    ap.add_argument("--out", default=None, help="guardar el informe JSON en esta ruta")
    a = ap.parse_args(argv)
    result = audit(a.dir, read_pdfs=not a.no_pdf)
    _print_table(result)
    if a.out:
        with open(a.out, "w", encoding="utf-8", newline="\n") as fh:
            json.dump(result, fh, ensure_ascii=False, indent=1)
            fh.write("\n")
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
