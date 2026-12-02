"""Construye data/derived/article_units_v2: unidades limpias de recuperacion a partir de article_units_v1.

Capa derivada NO normativa (DERIVADA_NO_NORMATIVA). Reglas, deterministas y sin heuristicas por articulo:
  a) Excluye el ruido no normativo de nivel 1: PAGE_HEADER, EMPTY_PAGE y portadas que solo contienen el titulo
     (COVER sin ninguna palabra en minusculas). Las portadas con texto se conservan como SECTION_INTRO.
  b) Fusiona cada CONTINUATION (y cadenas de ellas) con la unidad anterior de la misma etiqueta: ningun articulo
     queda partido por un salto de pagina.
  c) Las unidades v1 NO_SEGMENTADA se resuelven sin inventar cortes: la pagina vacia se excluye y las de
     numeracion irregular se conservan enteras dentro de su unidad fusionada (v2 solo trabaja a nivel 1).
  d) El texto es literal: text es la concatenacion de los cortes v1 (page_text[char_start:char_end]) unidos por
     un salto de linea solo cuando el corte anterior no termina en uno. Cada segmento guarda su pagina, offsets,
     unit_id v1 y pasajes, y la unidad conserva la union ordenada de original_passage_ids (compatibilidad DIG).
  e) Las secciones de control documental (Apendice H: historial de versiones, con texto tachado) se conservan
     con is_normative=false: no tienen ventanas de busqueda ni relaciones extraidas.
  f) Cada unidad normativa de mas de WINDOW_THRESHOLD tokens MiniLM tiene ventanas de busqueda
     (search_windows.jsonl): cortes literales de su texto de WINDOW_TOKENS tokens con WINDOW_OVERLAP de solape,
     que apuntan a la unidad padre y a los pasajes de los segmentos que tocan. El texto de la unidad no cambia.
  g) Sobre el texto completo de cada unidad normativa (incluidas las partes que v1 tenia en paginas distintas) se
     extraen remisiones (cross_refs, resueltas a unit_id v2), marcadores de excepcion y de prohibicion/sancion.

Dependencias: biblioteca estandar + tokenizers (tokenizer.json local de all-MiniLM-L6-v2; nunca descarga).
  python scripts/build_clean_units.py              # genera (no sobrescribe)
  python scripts/build_clean_units.py --overwrite
  python scripts/build_clean_units.py --check      # reconstruye en memoria y compara con disco
  python scripts/build_clean_units.py --token-stats  # longitud en tokens MiniLM v1 vs v2
"""

import argparse
import bisect
import glob
import hashlib
import json
import os
import re
import sys
from collections import Counter, defaultdict

PROCESSOR_NAME = "sor_clean_unit_builder"
PROCESSOR_VERSION = "1.1.0"
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CORPUS_REL = "data/processed/rebuild_2026_08_corrected/passages_candidate.json"
GRAPH_REL = "data/processed/rebuild_2026_08_corrected/knowledge_graph_candidate.json"
V1_REL = "data/derived/article_units_v1"
OUT_REL = "data/derived/article_units_v2"
NORMATIVE_STATUS = "DERIVADA_NO_NORMATIVA"
SOR_ID_RE = re.compile(r"^SOR-[A-Za-z0-9]+-[A-Za-z0-9]+-P\d+-S\d+$")
HAS_PROSE = re.compile(r"[a-z]{2,}")
EXCLUDED_TYPES = {"PAGE_HEADER": "CABECERA_DE_PAGINA", "EMPTY_PAGE": "PAGINA_VACIA"}

# Secciones conservadas pero fuera del conjunto normativo activo (prefijo de etiqueta -> motivo).
NON_NORMATIVE_LABEL_PREFIXES = (("H1", "CONTROL_DOCUMENTAL_HISTORIAL_DE_VERSIONES"),)

DENSE_TOKEN_WINDOW = 256  # max_seq_length de all-MiniLM-L6-v2 (incluye [CLS] y [SEP])
WINDOW_THRESHOLD = 240    # tokens sin especiales a partir de los cuales una unidad tiene ventanas
WINDOW_TOKENS = 220
WINDOW_OVERLAP = 40


def _terms(*terms, flags=re.IGNORECASE):
    """Alternativa de terminos con espacios flexibles: un salto de linea o de pagina no rompe la coincidencia."""
    return re.compile(r"\b(?:" + "|".join(t.replace(" ", r"\s+") for t in terms) + r")\b", flags)


# Remisiones: los patrones de v1 (scripts/build_article_units.py) mas "Art.", "Appendix X" y "Annex X".
NUM = r"\d+(?:\s?\.\d+)*"
REF_PATTERNS = [
    ("ARTICLE", re.compile(r"\b(?:Articles?|Art\.)\s*(" + NUM + r")(?:\s*,?\s*points?\s+(\d+))?")),
    ("APPENDIX", re.compile(r"\b(?:Appendix|Annex)\s+([A-H](?:1(?:\s?\.\s?\d+)+)?)\b")),
    ("APPENDIX_SECTION", re.compile(r"\b([A-H]1(?:\s?\.\s?\d+)+)")),
    ("TABLE", re.compile(r"\btable\s+(\d+(?:\s?\.\s?\d+)+)", re.IGNORECASE)),
    ("SECTION", re.compile(r"\b(?:refer to|see|section|chapter)\s+(\d+(?:\s?\.\s?\d+)+)", re.IGNORECASE)),
    ("FIGURE", re.compile(r"\b(?:pictures?|figures?)\s+(\d+(?:\s?\.\s?\d+)*(?:\s?-\s?\d+(?:\s?\.\s?\d+)*)?)",
                          re.IGNORECASE)),
]
# Excepciones: los terminos de v1 mas los pedidos en la mision 8B.
EXCEPTION_RE = _terms("except", "exceptions?", "unless", "however", "although", "notwithstanding", "nevertheless",
                      "does not apply", "no score or penalty", "only if", "only when", "can only", "provided that",
                      "subject to", "will not be awarded if")
PROHIBITION_RES = (
    ("PROHIBITION", _terms("prohibited", "forbidden", "not allowed")),
    ("SANCTION", _terms(r"hansoku[\s-]*make", "shido", r"disqualif(?:ied|ication)")),
)


def sha256(s):
    return hashlib.sha256(s.encode("utf-8")).hexdigest()


def _dump(obj):
    return json.dumps(obj, ensure_ascii=False, indent=2, sort_keys=True) + "\n"


def _read(path):
    with open(path, "rb") as fh:
        return fh.read()


def _ws(s):
    return " ".join(s.split())


def norm_label(s):
    return re.sub(r"\s*\.\s*", ".", (s or "").strip()).rstrip(".")


def load_inputs(root=ROOT):
    corpus_raw = _read(os.path.join(root, CORPUS_REL))
    v1_raw = _read(os.path.join(root, V1_REL, "units.jsonl"))
    graph_raw = _read(os.path.join(root, GRAPH_REL))
    return {
        "passages": json.loads(corpus_raw.decode("utf-8")),
        "v1_units": [json.loads(line) for line in v1_raw.decode("utf-8").splitlines() if line.strip()],
        "graph_edges": json.loads(graph_raw.decode("utf-8")).get("edges", []),
        "raw": {"corpus": corpus_raw, "v1_units": v1_raw, "graph": graph_raw},
    }


def find_tokenizer_file():
    configured = os.environ.get("RRE_MODEL_PATH", "").strip()
    pattern = os.path.expanduser("~/.cache/huggingface/hub/models--sentence-transformers--all-MiniLM-L6-v2/snapshots/*")
    for path in ([configured] if configured else []) + sorted(glob.glob(pattern), reverse=True):
        if os.path.isfile(os.path.join(path, "tokenizer.json")):
            return os.path.join(path, "tokenizer.json")
    raise FileNotFoundError("No hay tokenizer.json local de all-MiniLM-L6-v2 (RRE_MODEL_PATH o cache de HF)")


def load_tokenizer(path=None):
    from tokenizers import Tokenizer
    path = path or find_tokenizer_file()
    tok = Tokenizer.from_file(path)
    tok.no_truncation()  # el tokenizer.json del snapshot trae truncado y relleno: se mide la longitud real
    tok.no_padding()
    return tok, hashlib.sha256(_read(path)).hexdigest()


def page_texts(passages):
    """pagina -> text_original. Los pasajes de una misma pagina comparten el texto completo de la pagina."""
    out = {}
    for p in passages:
        prev = out.setdefault(p["pdf_page_index"], p["text_original"])
        if prev != p["text_original"]:
            raise ValueError(f"Pagina {p['pdf_page_index']}: pasajes con text_original distinto")
    return out


def classify(unit):
    """Devuelve (accion, motivo) para una unidad v1 de nivel 1."""
    utype = unit["unit_type"]
    if utype in EXCLUDED_TYPES:
        return "EXCLUDE", EXCLUDED_TYPES[utype]
    if utype == "COVER":
        if HAS_PROSE.search(unit["derived_text"]):
            return "SECTION_INTRO", "PORTADA_CON_TEXTO"
        return "EXCLUDE", "PORTADA_SOLO_TITULO"
    if utype == "CONTINUATION":
        return "MERGE", None
    if utype == "ARTICLE":
        return "ARTICLE", None
    raise ValueError(f"Tipo de unidad v1 desconocido: {utype} ({unit['unit_id']})")


def non_normative_reason(label):
    for prefix, reason in NON_NORMATIVE_LABEL_PREFIXES:
        if (label or "").startswith(prefix):
            return reason
    return None


def _union(seq_of_lists):
    seen, out = set(), []
    for items in seq_of_lists:
        for x in items:
            if x not in seen:
                seen.add(x)
                out.append(x)
    return out


def segment_index(unit, offset):
    """Indice del segmento que contiene offset (el salto de union pertenece al segmento anterior)."""
    starts = [s["text_start"] for s in unit["segments"]]
    return max(0, bisect.bisect_right(starts, offset) - 1)


# --------------------------------------------------------------------------- unidades
def build_units(v1_units):
    level1 = sorted((u for u in v1_units if u["unit_level"] == 1), key=lambda u: (u["page"], u["char_start"]))
    groups, excluded, errors = [], [], []
    for u in level1:
        action, reason = classify(u)
        if action == "EXCLUDE":
            excluded.append({"v1_unit_id": u["unit_id"], "page": u["page"], "unit_type": u["unit_type"],
                             "reason": reason, "chars": len(u["derived_text"]),
                             "original_passage_ids": u["original_passage_ids"]})
        elif action == "MERGE":
            parent = groups[-1] if groups else None
            if parent is None or parent["label"] != u["article_label"]:
                errors.append({"code": "CONTINUACION_HUERFANA", "v1_unit_id": u["unit_id"],
                               "detail": f"etiqueta {u['article_label']!r} != unidad previa "
                                         f"{parent['label'] if parent else None!r}"})
                groups.append({"type": "ARTICLE", "label": u["article_label"], "members": [u], "reason": None})
            else:
                parent["members"].append(u)
        else:
            groups.append({"type": action, "label": u["article_label"], "members": [u], "reason": reason})

    units, v1_to_v2 = [], {}
    for g in groups:
        members = g["members"]
        uid = "AU2-" + members[0]["unit_id"][len("AU1-"):]
        text, segments = "", []
        for m in members:
            if text and not text.endswith("\n"):
                text += "\n"
            start = len(text)
            text += m["derived_text"]
            segments.append({"v1_unit_id": m["unit_id"], "v1_unit_type": m["unit_type"], "page": m["page"],
                             "char_start": m["char_start"], "char_end": m["char_end"],
                             "text_start": start, "text_end": len(text),
                             "original_passage_ids": m["original_passage_ids"],
                             "source_text_sha256": m["source_text_sha256"]})
            v1_to_v2[m["unit_id"]] = uid
        pages = _union([[m["page"]] for m in members])
        nn_reason = non_normative_reason(g["label"])
        units.append({
            "unit_id": uid,
            "unit_type": g["type"],
            "article_label": g["label"],
            "heading": members[0].get("heading"),
            "text": text,
            "text_sha256": sha256(text),
            "pages": pages,
            "segments": segments,
            "merged_continuations": len(members) - 1,
            "original_passage_ids": _union(m["original_passage_ids"] for m in members),
            "is_normative": nn_reason is None,
            "non_normative_reason": nn_reason,
            "v1_non_segmentation_reasons": sorted({m["non_segmentation_reason"] for m in members
                                                   if m.get("non_segmentation_reason")}),
            "inclusion_reason": g["reason"],
            "normative_status": NORMATIVE_STATUS,
            "relation_to_official": "Union literal de cortes de las paginas PDF "
                                    f"{pages[0]}-{pages[-1]} del documento oficial SOR 2026-08; no constituye "
                                    "fuente normativa. Citar siempre por original_passage_ids.",
            "build_method": f"{PROCESSOR_NAME}/{PROCESSOR_VERSION}",
        })
    return units, excluded, errors, v1_to_v2


# --------------------------------------------------------------------------- ventanas de busqueda
def build_windows(units, tokenizer):
    windows = []
    stride = WINDOW_TOKENS - WINDOW_OVERLAP
    for u in units:
        enc = tokenizer.encode(u["text"], add_special_tokens=False)
        n = len(enc.ids)
        u["token_count"] = n
        u["search_window_ids"] = []
        if not u["is_normative"] or n <= WINDOW_THRESHOLD:
            continue
        start = 0
        while True:
            end = min(start + WINDOW_TOKENS, n)
            cs, ce = enc.offsets[start][0], enc.offsets[end - 1][1]
            segs = u["segments"][segment_index(u, cs):segment_index(u, ce - 1) + 1]
            wid = f"{u['unit_id']}-W{len(u['search_window_ids']):02d}"
            windows.append({
                "window_id": wid, "unit_id": u["unit_id"], "article_label": u["article_label"],
                "char_start": cs, "char_end": ce, "token_start": start, "token_end": end,
                "text": u["text"][cs:ce], "text_sha256": sha256(u["text"][cs:ce]),
                "pages": _union([[s["page"]] for s in segs]),
                "original_passage_ids": _union(s["original_passage_ids"] for s in segs),
                "normative_status": NORMATIVE_STATUS,
            })
            u["search_window_ids"].append(wid)
            if end == n:
                break
            start += stride
    return windows


# --------------------------------------------------------------------------- relaciones y marcadores
def _crossing(unit, start, end):
    return segment_index(unit, start) != segment_index(unit, end - 1)


def heading_end(unit):
    """Fin del encabezado propio de la unidad (su titulo es el prefijo literal del texto)."""
    heading = unit.get("heading") or ""
    return len(heading) if heading and unit["text"].startswith(heading) else 0


def find_refs(unit):
    text, found = unit["text"], []
    for kind, rx in REF_PATTERNS:
        for m in rx.finditer(text):
            found.append((m.start(), -(m.end() - m.start()), kind, m))
    refs, taken = [], []
    for start, _neg_len, kind, m in sorted(found, key=lambda x: (x[0], x[1], x[2])):
        if any(start < e and m.end() > s for s, e in taken):  # se queda la coincidencia mas larga
            continue
        taken.append((start, m.end()))
        target = norm_label(m.group(1)).replace(" ", "")
        if kind == "ARTICLE":
            target = "Article " + target
        if start < heading_end(unit) and target == unit["article_label"]:
            continue  # la etiqueta propia en el titulo no es una remision
        refs.append({"type": kind, "raw": _ws(m.group(0)), "char_start": start, "char_end": m.end(),
                     "target": target,
                     "point": m.group(2) if kind == "ARTICLE" else None,
                     "crosses_page_break": _crossing(unit, start, m.end())})
    return refs


def resolve_refs(units):
    by_label = defaultdict(list)
    for u in units:
        if u["article_label"]:
            by_label[u["article_label"]].append(u["unit_id"])

    def lookup(label, alternatives):
        candidates = [label] + alternatives
        for cand in candidates:
            if by_label.get(cand):
                return by_label[cand], "RESUELTA"
        for cand in candidates:  # subapartado sin unidad propia: el apartado mas especifico que lo contiene
            parts = cand.split(".")
            while len(parts) > 1:
                parts.pop()
                if by_label.get(".".join(parts)):
                    return by_label[".".join(parts)], "RESUELTA_POR_PREFIJO"
        return [], "NO_RESUELTA"

    for u in units:
        for r in u.get("cross_refs", []):
            kind, target = r["type"], r["target"]
            if kind == "FIGURE":
                ids, res = [], "NO_APLICA_FIGURA"
            elif kind == "ARTICLE":
                ids, res = lookup(target, [target[len("Article "):]])
            elif kind == "APPENDIX" and len(target) == 1:
                first = next((x["unit_id"] for x in units if (x["article_label"] or "").startswith(target + "1")), None)
                ids, res = ([first], "RESUELTA_INICIO_DE_APENDICE") if first else ([], "NO_RESUELTA")
            else:
                ids, res = lookup(target, ["Article " + target])
            r["target_unit_ids"] = ids
            r["resolution"] = res
            r["self_reference"] = ids == [u["unit_id"]]


def find_markers(unit, rx, kind=None):
    out = []
    for m in rx.finditer(unit["text"]):
        item = {"marker": re.sub(r"\s*-\s*", "-", _ws(m.group(0)).lower()), "char_start": m.start(), "char_end": m.end(),
                "crosses_page_break": _crossing(unit, m.start(), m.end())}
        if kind:
            item["kind"] = kind
        out.append(item)
    return out


def extract_relations(units):
    for u in units:
        if not u["is_normative"]:
            u["cross_refs"], u["exception_markers"], u["prohibition_markers"] = [], [], []
            continue
        u["cross_refs"] = find_refs(u)
        u["exception_markers"] = find_markers(u, EXCEPTION_RE)
        u["prohibition_markers"] = sorted((x for kind, rx in PROHIBITION_RES for x in find_markers(u, rx, kind)),
                                          key=lambda x: (x["char_start"], x["kind"]))
    resolve_refs(units)


def compare_relations(units, v1_units, graph_edges):
    """Relaciones v2 frente a las de v1 (mismas unidades, offsets trasladados) y frente al KnowledgeGraph."""
    v1_by_id = {u["unit_id"]: u for u in v1_units}
    normative = [u for u in units if u["is_normative"]]

    def overlaps(a, items):
        return any(a[0] < i["char_end"] and a[1] > i["char_start"] for i in items)

    def v1_spans(u, field):
        spans = []
        for s in u["segments"]:
            delta = s["text_start"] - s["char_start"]
            for item in v1_by_id[s["v1_unit_id"]].get(field) or []:
                end = item.get("char_end", item["char_start"] + len(item.get("marker", "")))
                spans.append((item["char_start"] + delta, end + delta))
        return spans

    out = {"normative_units": len(normative), "non_normative_units": len(units) - len(normative)}
    for field, v1_field in (("cross_refs", "cross_refs"), ("exception_markers", "exception_markers")):
        v2_items = [(u, x) for u in normative for x in u[field]]
        v1_items = [(u, sp) for u in normative for sp in v1_spans(u, v1_field)]
        retained = sum(1 for u, sp in v1_items if overlaps(sp, u[field]))
        new = [(u, x) for u, x in v2_items
               if not any(x["char_start"] < sp[1] and x["char_end"] > sp[0] for sp in v1_spans(u, v1_field))]
        block = {"v2_total": len(v2_items), "v1_total": len(v1_items), "v1_retained": retained,
                 "v1_lost": len(v1_items) - retained, "new_vs_v1": len(new),
                 "crossing_page_break": sum(1 for _u, x in v2_items if x["crosses_page_break"]),
                 "new_vs_v1_crossing_page_break": sum(1 for _u, x in new if x["crosses_page_break"]),
                 "units_with": sum(1 for u in normative if u[field])}
        if field == "cross_refs":
            block["by_type"] = dict(sorted(Counter(x["type"] for _u, x in v2_items).items()))
            block["by_resolution"] = dict(sorted(Counter(x["resolution"] for _u, x in v2_items).items()))
            block["new_vs_v1_by_type"] = dict(sorted(Counter(x["type"] for _u, x in new).items()))
        else:
            block["by_marker"] = dict(sorted(Counter(x["marker"] for _u, x in v2_items).items()))
        out[field] = block
    prohib = [x for u in normative for x in u["prohibition_markers"]]
    out["prohibition_markers"] = {
        "v2_total": len(prohib), "v1_total": 0,
        "by_kind": dict(sorted(Counter(x["kind"] for x in prohib).items())),
        "by_marker": dict(sorted(Counter(x["marker"] for x in prohib).items())),
        "crossing_page_break": sum(1 for x in prohib if x["crosses_page_break"]),
        "units_with": sum(1 for u in normative if u["prohibition_markers"])}

    units_of_passage = defaultdict(set)
    for u in units:
        for pid in u["original_passage_ids"]:
            units_of_passage[pid].add(u["unit_id"])
    v2_pairs = {(u["unit_id"], t) for u in normative for r in u["cross_refs"]
                for t in r["target_unit_ids"] if t != u["unit_id"]}
    kg_pairs_per_edge = [{(a, b) for a in units_of_passage[e["source"]] for b in units_of_passage[e["target"]]}
                         for e in graph_edges]
    kg_pairs = set().union(*kg_pairs_per_edge) if kg_pairs_per_edge else set()
    by_id = {u["unit_id"]: u for u in units}
    refs_by_page = defaultdict(set)  # pagina -> unidades destino de las remisiones de cualquier unidad normativa
    for u in normative:
        for r in u["cross_refs"]:
            for page in u["pages"]:
                refs_by_page[page].update(r["target_unit_ids"])
    passage_pages = defaultdict(set)
    for u in units:
        for s in u["segments"]:
            for pid in s["original_passage_ids"]:
                passage_pages[pid].add(s["page"])

    def kg_miss_reason(edge):
        sources = [by_id[x] for x in units_of_passage[edge["source"]]]
        if not any(x["is_normative"] for x in sources):
            return "ORIGEN_NO_NORMATIVO"
        target = norm_label(edge.get("target_article") or "")
        if any((x["article_label"] or "").startswith(target + ".") for x in sources):
            return "ETIQUETA_JERARQUICA_EN_ENCABEZADO"
        if any(units_of_passage[edge["target"]] & refs_by_page[page] for page in passage_pages[edge["source"]]):
            return "REMISION_DE_OTRA_UNIDAD_DE_LA_MISMA_PAGINA"
        if any(by_id[t]["pages"][0] in passage_pages[edge["source"]] for t in units_of_passage[edge["target"]]):
            return "ENCABEZADO_DE_ARTICULO_VECINO_EN_LA_PAGINA"  # el grafo trabaja con el texto de pagina completo
        return "NO_DETECTADA_EN_V2"
    out["knowledge_graph"] = {
        "edges": len(graph_edges),
        "relation_types": dict(sorted(Counter(e.get("relation_type") for e in graph_edges).items())),
        "edges_found_in_v2": sum(1 for pairs in kg_pairs_per_edge if pairs & v2_pairs),
        "edges_not_found_by_reason": dict(sorted(Counter(
            kg_miss_reason(e) for e, pairs in zip(graph_edges, kg_pairs_per_edge) if not pairs & v2_pairs).items())),
        "edges_unmapped_to_v2_units": sum(1 for pairs in kg_pairs_per_edge if not pairs),
        "v2_resolved_unit_pairs": len(v2_pairs),
        "v2_unit_pairs_not_in_kg": len(v2_pairs - kg_pairs),
        "v2_unit_pairs_not_in_kg_crossing_page_break": len({
            (u["unit_id"], t) for u in normative for r in u["cross_refs"] if r["crosses_page_break"]
            for t in r["target_unit_ids"] if t != u["unit_id"]} - kg_pairs),
    }
    return out


# --------------------------------------------------------------------------- validacion
def validate(units, windows, excluded, errors, v1_units, passages):
    pages = page_texts(passages)
    passage_ids = {p["passage_id"] for p in passages}
    level1 = {u["unit_id"]: u for u in v1_units if u["unit_level"] == 1}
    unit_ids = {u["unit_id"] for u in units}
    checks = Counter()
    failures = list(errors)

    def fail(code, uid, detail):
        failures.append({"code": code, "unit_id": uid, "detail": detail})

    def check_pids(uid, pids):
        if not pids:
            fail("SIN_PASAJES", uid, "")
        for pid in pids:
            if not SOR_ID_RE.match(pid) or pid not in passage_ids:
                fail("PASAJE_INEXISTENTE", uid, pid)

    if len(unit_ids) != len(units):
        fail("ID_DUPLICADO", None, "")
    covered = Counter()
    for u in units:
        uid = u["unit_id"]
        if u["unit_type"] not in ("ARTICLE", "SECTION_INTRO"):
            fail("TIPO_NO_PERMITIDO", uid, u["unit_type"])
        if u["text_sha256"] != sha256(u["text"]):
            fail("SHA_TEXTO", uid, "")
        rebuilt = ""
        for s in u["segments"]:
            covered[s["v1_unit_id"]] += 1
            v1 = level1.get(s["v1_unit_id"])
            page_slice = pages[s["page"]][s["char_start"]:s["char_end"]]
            if v1 is None:
                fail("SEGMENTO_SIN_V1", uid, s["v1_unit_id"])
                continue
            if u["text"][s["text_start"]:s["text_end"]] != page_slice:
                fail("LITERALIDAD", uid, f"{s['v1_unit_id']} no coincide con la pagina {s['page']}")
            if page_slice != v1["derived_text"] or sha256(pages[s["page"]]) != s["source_text_sha256"]:
                fail("LITERALIDAD_V1", uid, s["v1_unit_id"])
            if s["original_passage_ids"] != v1["original_passage_ids"]:
                fail("MAPEO_SEGMENTO", uid, s["v1_unit_id"])
            if v1["unit_type"] in EXCLUDED_TYPES:
                fail("RUIDO_INCLUIDO", uid, s["v1_unit_id"])
            if rebuilt and not rebuilt.endswith("\n"):
                rebuilt += "\n"
            if len(rebuilt) != s["text_start"]:
                fail("OFFSETS", uid, s["v1_unit_id"])
            rebuilt += page_slice
            checks["segments"] += 1
        if rebuilt != u["text"]:
            fail("RECONSTRUCCION", uid, "el texto no es la union literal de sus segmentos")
        if u["segments"][0]["v1_unit_type"] == "CONTINUATION":
            fail("CONTINUACION_HUERFANA", uid, u["segments"][0]["v1_unit_id"])
        if u["original_passage_ids"] != _union(s["original_passage_ids"] for s in u["segments"]):
            fail("MAPEO_PASAJES", uid, "original_passage_ids != union de los segmentos")
        check_pids(uid, u["original_passage_ids"])
        if u["is_normative"] != (non_normative_reason(u["article_label"]) is None):
            fail("NORMATIVIDAD", uid, u["article_label"])
        if u["is_normative"] and u["token_count"] > WINDOW_THRESHOLD and not u["search_window_ids"]:
            fail("SIN_VENTANAS", uid, str(u["token_count"]))
        if (not u["is_normative"] or u["token_count"] <= WINDOW_THRESHOLD) and u["search_window_ids"]:
            fail("VENTANAS_SOBRANTES", uid, "")
        if not u["is_normative"] and (u["cross_refs"] or u["exception_markers"] or u["prohibition_markers"]):
            fail("RELACIONES_EN_NO_NORMATIVA", uid, "")
        for r in u["cross_refs"]:
            rx = dict(REF_PATTERNS)[r["type"]]
            if not rx.fullmatch(u["text"], r["char_start"], r["char_end"]) or \
                    _ws(u["text"][r["char_start"]:r["char_end"]]) != r["raw"]:
                fail("OFFSET_REFERENCIA", uid, r["raw"])
            if any(t not in unit_ids for t in r["target_unit_ids"]):
                fail("DESTINO_INEXISTENTE", uid, r["raw"])
        for mk in u["exception_markers"]:
            if not EXCEPTION_RE.fullmatch(u["text"], mk["char_start"], mk["char_end"]):
                fail("OFFSET_EXCEPCION", uid, mk["marker"])
        for mk in u["prohibition_markers"]:
            if not dict(PROHIBITION_RES)[mk["kind"]].fullmatch(u["text"], mk["char_start"], mk["char_end"]):
                fail("OFFSET_PROHIBICION", uid, mk["marker"])
        checks["units"] += 1

    by_unit = {u["unit_id"]: u for u in units}
    win_by_unit = defaultdict(list)
    for w in windows:
        win_by_unit[w["unit_id"]].append(w)
        parent = by_unit.get(w["unit_id"])
        if parent is None or not parent["is_normative"]:
            fail("VENTANA_SIN_PADRE_NORMATIVO", w["window_id"], w["unit_id"])
            continue
        if parent["text"][w["char_start"]:w["char_end"]] != w["text"] or w["text_sha256"] != sha256(w["text"]):
            fail("VENTANA_NO_LITERAL", w["window_id"], "")
        if not 0 < w["token_end"] - w["token_start"] <= WINDOW_TOKENS:
            fail("VENTANA_TAMANO", w["window_id"], str(w["token_end"] - w["token_start"]))
        if not set(w["original_passage_ids"]) <= set(parent["original_passage_ids"]):
            fail("VENTANA_MAPEO", w["window_id"], "")
        check_pids(w["window_id"], w["original_passage_ids"])
        checks["windows"] += 1
    for uid, ws in win_by_unit.items():
        u = by_unit.get(uid)
        if u is None:
            continue
        if [w["window_id"] for w in ws] != u["search_window_ids"]:
            fail("VENTANAS_INDICE", uid, "")
        if ws[0]["token_start"] != 0 or ws[-1]["token_end"] != u["token_count"]:
            fail("VENTANAS_COBERTURA", uid, "")
        for a, b in zip(ws, ws[1:]):
            if a["token_end"] - b["token_start"] != WINDOW_OVERLAP and b["token_end"] != u["token_count"]:
                fail("VENTANAS_SOLAPE", uid, f"{a['window_id']}->{b['window_id']}")
            if b["token_start"] >= a["token_end"]:
                fail("VENTANAS_HUECO", uid, f"{a['window_id']}->{b['window_id']}")

    for e in excluded:
        covered[e["v1_unit_id"]] += 1
    for v1_id in level1:
        if covered[v1_id] != 1:
            fail("PARTICION_V1", v1_id, f"aparece {covered[v1_id]} veces en v2 + exclusiones")

    mapped = set(_union(u["original_passage_ids"] for u in units))
    excluded_pids = defaultdict(set)
    for e in excluded:
        for pid in e["original_passage_ids"]:
            excluded_pids[pid].add(e["reason"])
    unmapped_detail = []
    for pid in sorted(passage_ids - mapped):
        if pid not in excluded_pids:
            fail("PASAJE_SIN_DESTINO", pid, "ni en una unidad v2 ni en una exclusion")
        unmapped_detail.append({"passage_id": pid, "excluded_as": sorted(excluded_pids.get(pid, []))})

    return {
        "accepted": not failures,
        "failures": failures,
        "checks": {
            "units": checks["units"],
            "segments_verified_literal": checks["segments"],
            "search_windows_verified_literal": checks["windows"],
            "v1_level1_units": len(level1),
            "v1_level1_partitioned": sum(1 for v in level1 if covered[v] == 1),
            "page_headers_in_v2": sum(1 for u in units for s in u["segments"] if s["v1_unit_type"] == "PAGE_HEADER"),
            "orphan_continuations": sum(1 for u in units if u["segments"][0]["v1_unit_type"] == "CONTINUATION"),
            "passages_total": len(passage_ids),
            "passages_mapped": len(mapped),
            "passages_only_in_excluded_noise": unmapped_detail,
        },
        "unit_types": dict(sorted(Counter(u["unit_type"] for u in units).items())),
    }


# --------------------------------------------------------------------------- artefactos
def _percentiles(values):
    v = sorted(values)
    if not v:
        return {}
    at = lambda q: v[min(len(v) - 1, int(q * len(v)))]  # noqa: E731
    return {"n": len(v), "min": v[0], "p50": at(0.5), "p90": at(0.9), "p99": at(0.99), "max": v[-1]}


def build_artifacts(inputs, tokenizer, tokenizer_sha256):
    passages, v1_units, raw = inputs["passages"], inputs["v1_units"], inputs["raw"]
    units, excluded, errors, v1_to_v2 = build_units(v1_units)
    windows = build_windows(units, tokenizer)
    extract_relations(units)
    report = validate(units, windows, excluded, errors, v1_units, passages)
    normative = [u for u in units if u["is_normative"]]
    v1_reasons = {u["unit_id"]: u.get("non_segmentation_reason") for u in v1_units}
    stats = {
        "units_total": len(units),
        "unit_types": report["unit_types"],
        "normative_units": len(normative),
        "non_normative_units": [{"unit_id": u["unit_id"], "article_label": u["article_label"],
                                 "reason": u["non_normative_reason"], "pages": len(u["pages"]),
                                 "tokens": u["token_count"]} for u in units if not u["is_normative"]],
        "excluded_v1_units": dict(sorted(Counter(e["reason"] for e in excluded).items())),
        "merged_continuations": sum(u["merged_continuations"] for u in units),
        "multi_page_units": sum(1 for u in units if len(u["pages"]) > 1),
        "max_pages_per_unit": max(len(u["pages"]) for u in units),
        "chars": _percentiles(len(u["text"]) for u in units),
        "tokens_normative_units": _percentiles(u["token_count"] for u in normative),
        f"normative_units_over_{WINDOW_THRESHOLD}_tokens": sum(1 for u in normative
                                                               if u["token_count"] > WINDOW_THRESHOLD),
        "search_windows": {"total": len(windows), "units_with_windows": len({w["unit_id"] for w in windows}),
                           "tokens": _percentiles(w["token_end"] - w["token_start"] for w in windows),
                           "window_tokens": WINDOW_TOKENS, "overlap_tokens": WINDOW_OVERLAP,
                           "threshold_tokens": WINDOW_THRESHOLD},
        "relations": compare_relations(units, v1_units, inputs["graph_edges"]),
        "v1_unsegmented_resolution": [
            {"v1_unit_id": e["v1_unit_id"], "resolution": "EXCLUIDA:" + e["reason"]}
            for e in excluded if e["reason"] == "PAGINA_VACIA"
        ] + [
            {"v1_unit_id": s["v1_unit_id"], "resolution": f"INTEGRADA_LITERAL_EN:{u['unit_id']}",
             "v1_reason": v1_reasons[s["v1_unit_id"]]}
            for u in units for s in u["segments"] if v1_reasons.get(s["v1_unit_id"])
        ],
    }
    metadata = {
        "description": "Unidades limpias de recuperacion: sin cabeceras ni portadas vacias y sin articulos partidos "
                       "por salto de pagina. No es fuente normativa; cada segmento es un corte literal de la pagina.",
        "normative_status": NORMATIVE_STATUS,
        "processor": PROCESSOR_NAME,
        "processor_version": PROCESSOR_VERSION,
        "build_command": "python scripts/build_clean_units.py --overwrite",
        "id_scheme": "AU2-P<page>-<seq>: hereda el sufijo de la primera unidad v1; ventanas <unit_id>-W<nn>",
        "input_corpus": CORPUS_REL,
        "input_corpus_file_sha256": hashlib.sha256(raw["corpus"]).hexdigest(),
        "input_v1_units": V1_REL + "/units.jsonl",
        "input_v1_units_file_sha256": hashlib.sha256(raw["v1_units"]).hexdigest(),
        "input_knowledge_graph": GRAPH_REL,
        "input_knowledge_graph_file_sha256": hashlib.sha256(raw["graph"]).hexdigest(),
        "tokenizer": "sentence-transformers/all-MiniLM-L6-v2 tokenizer.json (sin truncado ni especiales)",
        "tokenizer_file_sha256": tokenizer_sha256,
        "segment_joiner": "salto de linea solo si el corte anterior no termina en uno",
        "non_normative_label_prefixes": dict(NON_NORMATIVE_LABEL_PREFIXES),
        "search_windows": {"threshold_tokens": WINDOW_THRESHOLD, "window_tokens": WINDOW_TOKENS,
                           "overlap_tokens": WINDOW_OVERLAP},
        "unit_fields": sorted(units[0].keys()),
        "window_fields": sorted(windows[0].keys()) if windows else [],
    }
    files = {
        "units.jsonl": "".join(json.dumps(u, ensure_ascii=False, sort_keys=True) + "\n" for u in units),
        "search_windows.jsonl": "".join(json.dumps(w, ensure_ascii=False, sort_keys=True) + "\n" for w in windows),
        "excluded.jsonl": "".join(json.dumps(e, ensure_ascii=False, sort_keys=True) + "\n" for e in excluded),
        "traceability_map.json": _dump({"v1_to_v2": dict(sorted(v1_to_v2.items())),
                                        "v1_excluded": {e["v1_unit_id"]: e["reason"] for e in excluded}}),
        "metadata.json": _dump(metadata),
        "stats.json": _dump(stats),
        "validation_report.json": _dump(report),
    }
    files["hashes.json"] = _dump({"artifacts_sha256": {k: sha256(v) for k, v in sorted(files.items())},
                                  "input_corpus_file_sha256": metadata["input_corpus_file_sha256"],
                                  "input_v1_units_file_sha256": metadata["input_v1_units_file_sha256"],
                                  "input_knowledge_graph_file_sha256": metadata["input_knowledge_graph_file_sha256"],
                                  "tokenizer_file_sha256": tokenizer_sha256,
                                  "processor_version": PROCESSOR_VERSION})
    return files, units, windows, stats, report


def check_against_disk(files, out_dir):
    diffs = []
    for name, content in files.items():
        fp = os.path.join(out_dir, name)
        if not os.path.exists(fp):
            diffs.append(f"{name}: ausente")
        elif _read(fp).decode("utf-8").replace("\r\n", "\n") != content:
            diffs.append(f"{name}: difiere")
    extra = sorted(set(os.listdir(out_dir)) - set(files) - set(EMBEDDING_FILES)) if os.path.isdir(out_dir) else []
    diffs += [f"{name}: sobrante" for name in extra]
    return diffs


# --------------------------------------------------------------------------- matriz densa de unidades (Mision 9)
# Paso aparte (--build-embeddings): necesita sentence-transformers, onnxruntime y onnx. Los documentos y su texto de
# embedding los define UnitRetrievalIndex (src/rre_engine.py): la matriz se construye con el mismo indice que la
# consume, asi el orden de filas y el texto no pueden divergir. Se guarda la salida PyTorch (backend de produccion)
# y se exige equivalencia con ONNX (coseno >= EMBEDDING_COS_MIN en cada fila).
EMBEDDING_FILES = ("unit_dense_embeddings.npy", "unit_dense_embeddings_meta.json")
EMBEDDING_COS_MIN = 0.9999
EMBEDDING_MODEL = "sentence-transformers/all-MiniLM-L6-v2"
_ONNX_SNAPSHOT_FILES = ("config.json", "modules.json", "sentence_bert_config.json", "tokenizer.json",
                        "tokenizer_config.json", "special_tokens_map.json", "vocab.txt",
                        os.path.join("1_Pooling", "config.json"))


def _src_path():
    for p in (ROOT, os.path.join(ROOT, "src")):
        if p not in sys.path:
            sys.path.insert(0, p)


def _unit_index(out_dir, passages, dense_model=None):
    _src_path()
    from rre_engine import UnitRetrievalIndex
    return UnitRetrievalIndex(out_dir, {p["passage_id"]: p for p in passages}, dense_model=dense_model)


def _onnx_embedder(snapshot, workdir):
    """OnnxEmbedder del snapshot; si no trae model.onnx se exporta desde los pesos locales a un directorio temporal."""
    import shutil
    _src_path()
    from onnx_embedder import OnnxEmbedder, export_onnx, find_onnx_model
    if find_onnx_model(snapshot):
        return OnnxEmbedder(snapshot)
    for rel in _ONNX_SNAPSHOT_FILES:
        if os.path.isfile(os.path.join(snapshot, rel)):
            os.makedirs(os.path.dirname(os.path.join(workdir, rel)), exist_ok=True)
            shutil.copy(os.path.join(snapshot, rel), os.path.join(workdir, rel))
    export_onnx(snapshot, os.path.join(workdir, "onnx", "model.onnx"))
    return OnnxEmbedder(workdir)


def build_embeddings(out_dir, passages):
    import tempfile
    import numpy as np
    from sentence_transformers import SentenceTransformer
    _src_path()
    import rre_engine

    snapshot = os.path.dirname(find_tokenizer_file())
    index = _unit_index(out_dir, passages)
    texts = [d["embed_text"] for d in index.docs]
    torch_model = SentenceTransformer(snapshot, local_files_only=True)
    matrix = np.asarray(torch_model.encode(texts, batch_size=32, normalize_embeddings=True), dtype=np.float32)
    with tempfile.TemporaryDirectory() as workdir:
        onnx_matrix = _onnx_embedder(snapshot, workdir).encode(texts, batch_size=32, normalize_embeddings=True)
    cos = (matrix * onnx_matrix).sum(axis=1)
    if float(cos.min()) < EMBEDDING_COS_MIN:
        raise ValueError(f"ONNX y PyTorch no son equivalentes: coseno minimo {cos.min():.6f} en "
                         f"{index.docs[int(cos.argmin())]['doc_id']}")
    weights = os.path.join(snapshot, "model.safetensors")
    meta = {
        "description": "Embeddings densos de las unidades normativas v2 y sus ventanas (filas en el orden de doc_ids).",
        "model": EMBEDDING_MODEL,
        "model_snapshot": os.path.basename(snapshot),
        "model_weights_sha256": hashlib.sha256(_read(weights)).hexdigest() if os.path.isfile(weights) else None,
        "backend": "torch",
        "normalized": True,
        "dtype": "float32",
        "shape": list(matrix.shape),
        "embed_text": "texto de la unidad; ventana con char_start > 0: encabezado de la unidad + espacio + ventana",
        "doc_ids": [d["doc_id"] for d in index.docs],
        # Hashes con finales LF, como los calcula UnitRetrievalIndex al cargar la matriz.
        "units_jsonl_sha256": index.units_sha256,
        "search_windows_jsonl_sha256": index.windows_sha256,
        "onnx_equivalence": {"cos_min": round(float(cos.min()), 7), "cos_mean": round(float(cos.mean()), 7),
                             "threshold": EMBEDDING_COS_MIN},
        "build_command": "python scripts/build_clean_units.py --build-embeddings",
    }
    np.save(os.path.join(out_dir, rre_engine.UNIT_DENSE_MATRIX), matrix)
    with open(os.path.join(out_dir, rre_engine.UNIT_DENSE_META), "w", encoding="utf-8", newline="\n") as fh:
        fh.write(_dump(meta))
    return meta


def check_embeddings(out_dir, passages):
    """La matriz en disco corresponde a las unidades y ventanas actuales (sin modelo: hashes, ids y forma)."""
    if not all(os.path.isfile(os.path.join(out_dir, n)) for n in EMBEDDING_FILES):
        return ["matriz de unidades: ausente (python scripts/build_clean_units.py --build-embeddings)"]
    index = _unit_index(out_dir, passages)
    return [] if index.dense_source == "precalculada" else [f"matriz de unidades: {index.dense_source}"]


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--overwrite", action="store_true")
    ap.add_argument("--check", action="store_true", help="reconstruye en memoria y compara con los artefactos")
    ap.add_argument("--token-stats", action="store_true", help="imprime longitud en tokens MiniLM v1 vs v2")
    ap.add_argument("--build-embeddings", action="store_true",
                    help="genera la matriz densa de unidades (PyTorch, validada contra ONNX)")
    ap.add_argument("--out", default=os.path.join(ROOT, OUT_REL))
    a = ap.parse_args(argv)
    if a.build_embeddings:
        meta = build_embeddings(a.out, load_inputs()["passages"])
        print(json.dumps({k: meta[k] for k in ("shape", "backend", "onnx_equivalence", "model_snapshot")}, indent=1))
        return 0
    inputs = load_inputs()
    tokenizer, tok_sha = load_tokenizer()
    files, units, _windows, stats, report = build_artifacts(inputs, tokenizer, tok_sha)
    if load_inputs()["raw"] != inputs["raw"]:
        print("ERROR: las entradas cambiaron durante la construccion", file=sys.stderr)
        return 3
    if a.token_stats:
        v1_useful = [u["derived_text"] for u in inputs["v1_units"] if u["unit_level"] == 1 and u["unit_type"] in
                     ("ARTICLE", "CONTINUATION", "COVER")]
        count = lambda texts: _percentiles(len(e.ids) for e in tokenizer.encode_batch(texts))  # noqa: E731
        print(json.dumps({"v1_level1_useful": count(v1_useful), "v2": count([u["text"] for u in units]),
                          "v2_normative": stats["tokens_normative_units"]}, indent=1))
        return 0
    if a.check:
        diffs = check_against_disk(files, a.out)
        if not diffs and any(os.path.exists(os.path.join(a.out, n)) for n in EMBEDDING_FILES):
            diffs = check_embeddings(a.out, inputs["passages"])
        print("REPRODUCIBLE" if not diffs else "NO REPRODUCIBLE: " + "; ".join(diffs))
        return 0 if not diffs else 1
    if os.path.isdir(a.out) and os.listdir(a.out) and not a.overwrite:
        print(f"ERROR: {a.out} ya existe; use --check o --overwrite", file=sys.stderr)
        return 2
    os.makedirs(a.out, exist_ok=True)
    for name, content in files.items():
        with open(os.path.join(a.out, name), "w", encoding="utf-8", newline="\n") as fh:
            fh.write(content)
    summary = {k: stats[k] for k in ("units_total", "normative_units", "non_normative_units", "excluded_v1_units",
                                     "search_windows", "relations")}
    print(json.dumps(summary, indent=1, ensure_ascii=False))
    print(json.dumps({k: v for k, v in report["checks"].items() if k != "passages_only_in_excluded_noise"}
                     | {"failures": len(report["failures"])}, indent=1))
    for f in report["failures"][:20]:
        print("FALLO", f)
    print("ACEPTADA" if report["accepted"] else "NO ACEPTADA (ver validation_report.json)")
    return 0 if report["accepted"] else 1


if __name__ == "__main__":
    sys.exit(main())
