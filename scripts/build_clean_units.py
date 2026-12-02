"""Construye data/derived/article_units_v2: unidades limpias de recuperacion a partir de article_units_v1.

Capa derivada NO normativa (DERIVADA_NO_NORMATIVA). Reglas, deterministas y sin heuristicas por articulo:
  a) Excluye el ruido no normativo de nivel 1: PAGE_HEADER, EMPTY_PAGE y portadas que solo contienen el titulo
     (COVER sin ninguna palabra en minusculas). Las portadas con texto se conservan como SECTION_INTRO.
  b) Fusiona cada CONTINUATION (y cadenas de ellas) con la unidad anterior de la misma etiqueta: ningun articulo
     queda partido por un salto de pagina.
  c) Las unidades v1 NO_SEGMENTADA se resuelven sin inventar cortes: la pagina vacia se excluye y las de
     numeracion irregular se conservan enteras dentro de su unidad fusionada (v2 solo trabaja a nivel 1).
  d) El texto es literal: text es la concatenacion de los cortes v1 (page_text[char_start:char_end]) unidos por
     un salto de linea solo cuando el corte anterior no termina en uno. Cada segmento guarda su pagina, offsets
     y unit_id v1, y la unidad conserva la union ordenada de original_passage_ids (compatibilidad DIG).

Solo biblioteca estandar. Uso:
  python scripts/build_clean_units.py              # genera (no sobrescribe)
  python scripts/build_clean_units.py --overwrite
  python scripts/build_clean_units.py --check      # reconstruye en memoria y compara con disco
  python scripts/build_clean_units.py --token-stats  # informe de longitud en tokens MiniLM (requiere tokenizers)
"""

import argparse
import hashlib
import json
import os
import re
import sys
from collections import Counter, defaultdict

PROCESSOR_NAME = "sor_clean_unit_builder"
PROCESSOR_VERSION = "1.0.0"
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CORPUS_REL = "data/processed/rebuild_2026_08_corrected/passages_candidate.json"
V1_REL = "data/derived/article_units_v1"
OUT_REL = "data/derived/article_units_v2"
NORMATIVE_STATUS = "DERIVADA_NO_NORMATIVA"
SOR_ID_RE = re.compile(r"^SOR-[A-Za-z0-9]+-[A-Za-z0-9]+-P\d+-S\d+$")
HAS_PROSE = re.compile(r"[a-z]{2,}")
DENSE_TOKEN_WINDOW = 256  # max_seq_length de all-MiniLM-L6-v2 (incluye [CLS] y [SEP])

EXCLUDED_TYPES = {"PAGE_HEADER": "CABECERA_DE_PAGINA", "EMPTY_PAGE": "PAGINA_VACIA"}


def sha256(s):
    return hashlib.sha256(s.encode("utf-8")).hexdigest()


def _dump(obj):
    return json.dumps(obj, ensure_ascii=False, indent=2, sort_keys=True) + "\n"


def _read(path):
    with open(path, "rb") as fh:
        return fh.read()


def load_inputs(root=ROOT):
    corpus_raw = _read(os.path.join(root, CORPUS_REL))
    v1_raw = _read(os.path.join(root, V1_REL, "units.jsonl"))
    passages = json.loads(corpus_raw.decode("utf-8"))
    v1 = [json.loads(line) for line in v1_raw.decode("utf-8").splitlines() if line.strip()]
    return passages, v1, corpus_raw, v1_raw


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


def _union(seq_of_lists):
    seen, out = set(), []
    for items in seq_of_lists:
        for x in items:
            if x not in seen:
                seen.add(x)
                out.append(x)
    return out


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

    v1_to_v2 = {}
    units = []
    for g in groups:
        first = g["members"][0]
        uid = "AU2-" + first["unit_id"][len("AU1-"):]
        text, segments, offsets = "", [], {}
        for m in g["members"]:
            if text and not text.endswith("\n"):
                text += "\n"
            start = len(text)
            text += m["derived_text"]
            offsets[m["unit_id"]] = start
            segments.append({"v1_unit_id": m["unit_id"], "v1_unit_type": m["unit_type"], "page": m["page"],
                             "char_start": m["char_start"], "char_end": m["char_end"],
                             "text_start": start, "text_end": len(text),
                             "source_text_sha256": m["source_text_sha256"]})
            v1_to_v2[m["unit_id"]] = uid
        units.append({"_group": g, "_offsets": offsets, "unit_id": uid, "text": text, "segments": segments})

    out = []
    for u in units:
        g, members = u["_group"], u["_group"]["members"]

        def shift(item, member):
            item = dict(item)
            delta = u["_offsets"][member["unit_id"]] - member["char_start"]
            for key in ("char_start", "char_end"):
                if item.get(key) is not None:
                    item[key] += delta
            return item

        cross_refs = []
        for m in members:
            for ref in m.get("cross_refs") or []:
                ref = shift(ref, m)
                ref["resolved_unit_ids_v2"] = _union([[v1_to_v2[r]] for r in ref.get("resolved_unit_ids") or []
                                                      if r in v1_to_v2])
                cross_refs.append(ref)
        markers = [shift(mk, m) for m in members for mk in m.get("exception_markers") or []]
        pages = _union([[m["page"]] for m in members])
        out.append({
            "unit_id": u["unit_id"],
            "unit_type": g["type"],
            "article_label": g["label"],
            "heading": members[0].get("heading"),
            "text": u["text"],
            "text_sha256": sha256(u["text"]),
            "pages": pages,
            "segments": u["segments"],
            "merged_continuations": len(members) - 1,
            "original_passage_ids": _union(m["original_passage_ids"] for m in members),
            "cross_refs": cross_refs,
            "exception_markers": markers,
            "v1_non_segmentation_reasons": sorted({m["non_segmentation_reason"] for m in members
                                                   if m.get("non_segmentation_reason")}),
            "inclusion_reason": g["reason"],
            "normative_status": NORMATIVE_STATUS,
            "relation_to_official": "Union literal de cortes de las paginas PDF "
                                    f"{pages[0]}-{pages[-1]} del documento oficial SOR 2026-08; no constituye "
                                    "fuente normativa. Citar siempre por original_passage_ids.",
            "build_method": f"{PROCESSOR_NAME}/{PROCESSOR_VERSION}",
        })
    return out, excluded, errors, v1_to_v2


def validate(units, excluded, errors, v1_units, passages):
    pages = page_texts(passages)
    passage_ids = {p["passage_id"] for p in passages}
    level1 = {u["unit_id"]: u for u in v1_units if u["unit_level"] == 1}
    checks = Counter()
    failures = list(errors)

    def fail(code, uid, detail):
        failures.append({"code": code, "unit_id": uid, "detail": detail})

    seen_ids = set()
    covered = Counter()
    for u in units:
        uid = u["unit_id"]
        if uid in seen_ids:
            fail("ID_DUPLICADO", uid, "")
        seen_ids.add(uid)
        if u["unit_type"] not in ("ARTICLE", "SECTION_INTRO"):
            fail("TIPO_NO_PERMITIDO", uid, u["unit_type"])
        if u["text_sha256"] != sha256(u["text"]):
            fail("SHA_TEXTO", uid, "")
        rebuilt, segment_pids = "", []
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
            if v1["unit_type"] in EXCLUDED_TYPES:
                fail("RUIDO_INCLUIDO", uid, s["v1_unit_id"])
            if rebuilt and not rebuilt.endswith("\n"):
                rebuilt += "\n"
            if len(rebuilt) != s["text_start"]:
                fail("OFFSETS", uid, s["v1_unit_id"])
            rebuilt += page_slice
            segment_pids.append(v1["original_passage_ids"])
            checks["segments"] += 1
        if rebuilt != u["text"]:
            fail("RECONSTRUCCION", uid, "el texto no es la union literal de sus segmentos")
        if u["segments"][0]["v1_unit_type"] == "CONTINUATION":
            fail("CONTINUACION_HUERFANA", uid, u["segments"][0]["v1_unit_id"])
        if u["original_passage_ids"] != _union(segment_pids):
            fail("MAPEO_PASAJES", uid, "original_passage_ids != union de los segmentos")
        if not u["original_passage_ids"]:
            fail("SIN_PASAJES", uid, "")
        for pid in u["original_passage_ids"]:
            if not SOR_ID_RE.match(pid) or pid not in passage_ids:
                fail("PASAJE_INEXISTENTE", uid, pid)
        for mk in u["exception_markers"]:
            if not u["text"][mk["char_start"]:].lower().startswith(mk["marker"].lower()):
                fail("OFFSET_MARCADOR", uid, mk["marker"])
        for ref in u["cross_refs"]:
            # v1 guarda raw con los espacios normalizados (p. ej. "Article \n4" -> "Article 4").
            if " ".join(u["text"][ref["char_start"]:ref["char_end"]].split()) != ref["raw"]:
                fail("OFFSET_REFERENCIA", uid, ref["raw"])
        checks["units"] += 1

    for e in excluded:
        covered[e["v1_unit_id"]] += 1
    for v1_id in level1:
        if covered[v1_id] != 1:
            fail("PARTICION_V1", v1_id, f"aparece {covered[v1_id]} veces en v2 + exclusiones")

    mapped = set(_union(u["original_passage_ids"] for u in units))
    unmapped = sorted(passage_ids - mapped)
    unmapped_detail = []
    excluded_pids = defaultdict(list)
    for e in excluded:
        for pid in e["original_passage_ids"]:
            excluded_pids[pid].append(e["reason"])
    for pid in unmapped:
        if pid not in excluded_pids:
            fail("PASAJE_SIN_DESTINO", pid, "ni en una unidad v2 ni en una exclusion")
        unmapped_detail.append({"passage_id": pid, "excluded_as": sorted(set(excluded_pids.get(pid, [])))})

    types = Counter(u["unit_type"] for u in units)
    return {
        "accepted": not failures,
        "failures": failures,
        "checks": {
            "units": checks["units"],
            "segments_verified_literal": checks["segments"],
            "v1_level1_units": len(level1),
            "v1_level1_partitioned": sum(1 for v in level1 if covered[v] == 1),
            "page_headers_in_v2": sum(1 for u in units for s in u["segments"] if s["v1_unit_type"] == "PAGE_HEADER"),
            "orphan_continuations": sum(1 for u in units if u["segments"][0]["v1_unit_type"] == "CONTINUATION"),
            "passages_total": len(passage_ids),
            "passages_mapped": len(mapped),
            "passages_only_in_excluded_noise": unmapped_detail,
        },
        "unit_types": dict(sorted(types.items())),
    }


def build_artifacts(passages, v1_units, corpus_raw, v1_raw):
    units, excluded, errors, v1_to_v2 = build_units(v1_units)
    report = validate(units, excluded, errors, v1_units, passages)
    chars = sorted(len(u["text"]) for u in units)
    v1_reasons = {u["unit_id"]: u.get("non_segmentation_reason") for u in v1_units}
    stats = {
        "units_total": len(units),
        "unit_types": report["unit_types"],
        "excluded_v1_units": dict(sorted(Counter(e["reason"] for e in excluded).items())),
        "merged_continuations": sum(u["merged_continuations"] for u in units),
        "multi_page_units": sum(1 for u in units if len(u["pages"]) > 1),
        "max_pages_per_unit": max(len(u["pages"]) for u in units),
        "chars": {"min": chars[0], "median": chars[len(chars) // 2], "p90": chars[int(0.9 * len(chars))],
                  "max": chars[-1]},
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
        "id_scheme": "AU2-P<page>-<seq>: hereda el sufijo de la primera unidad v1 que la compone",
        "input_corpus": CORPUS_REL,
        "input_corpus_file_sha256": hashlib.sha256(corpus_raw).hexdigest(),
        "input_v1_units": V1_REL + "/units.jsonl",
        "input_v1_units_file_sha256": hashlib.sha256(v1_raw).hexdigest(),
        "segment_joiner": "salto de linea solo si el corte anterior no termina en uno",
        "unit_fields": sorted(units[0].keys()),
    }
    files = {
        "units.jsonl": "".join(json.dumps(u, ensure_ascii=False, sort_keys=True) + "\n" for u in units),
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
                                  "processor_version": PROCESSOR_VERSION})
    return files, units, stats, report


def _minilm_tokenizer():
    from tokenizers import Tokenizer
    import glob
    configured = os.environ.get("RRE_MODEL_PATH", "").strip()
    pattern = os.path.expanduser("~/.cache/huggingface/hub/models--sentence-transformers--all-MiniLM-L6-v2/snapshots/*")
    for path in ([configured] if configured else []) + sorted(glob.glob(pattern), reverse=True):
        if os.path.isfile(os.path.join(path, "tokenizer.json")):
            tok = Tokenizer.from_file(os.path.join(path, "tokenizer.json"))
            tok.no_truncation()  # el tokenizer.json del snapshot trae truncado y relleno: se mide la longitud real
            tok.no_padding()
            return tok
    raise FileNotFoundError("No hay tokenizer.json local de all-MiniLM-L6-v2")


def token_stats(texts, tokenizer):
    counts = sorted(len(e.ids) for e in tokenizer.encode_batch(list(texts), add_special_tokens=True))
    n = len(counts)
    pct = lambda q: counts[min(n - 1, int(q * n))]  # noqa: E731
    return {"n": n, "min": counts[0], "p50": pct(0.5), "p90": pct(0.9), "p99": pct(0.99), "max": counts[-1],
            f"over_{DENSE_TOKEN_WINDOW}": sum(c > DENSE_TOKEN_WINDOW for c in counts),
            "total": sum(counts)}


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--overwrite", action="store_true")
    ap.add_argument("--check", action="store_true", help="reconstruye en memoria y compara con los artefactos")
    ap.add_argument("--token-stats", action="store_true", help="imprime longitud en tokens MiniLM v1 vs v2")
    ap.add_argument("--out", default=os.path.join(ROOT, OUT_REL))
    a = ap.parse_args(argv)
    passages, v1_units, corpus_raw, v1_raw = load_inputs()
    files, units, stats, report = build_artifacts(passages, v1_units, corpus_raw, v1_raw)
    if load_inputs()[2:] != (corpus_raw, v1_raw):
        print("ERROR: las entradas cambiaron durante la construccion", file=sys.stderr)
        return 3
    if a.token_stats:
        tok = _minilm_tokenizer()
        v1_useful = [u["derived_text"] for u in v1_units if u["unit_level"] == 1 and u["unit_type"] in
                     ("ARTICLE", "CONTINUATION", "COVER")]
        print(json.dumps({"v1_level1_useful": token_stats(v1_useful, tok),
                          "v2": token_stats([u["text"] for u in units], tok)}, indent=1))
        return 0
    if a.check:
        diffs = []
        for name, content in files.items():
            fp = os.path.join(a.out, name)
            if not os.path.exists(fp):
                diffs.append(f"{name}: ausente")
            elif _read(fp).decode("utf-8").replace("\r\n", "\n") != content:
                diffs.append(f"{name}: difiere")
        print("REPRODUCIBLE" if not diffs else "NO REPRODUCIBLE: " + "; ".join(diffs))
        return 0 if not diffs else 1
    if os.path.isdir(a.out) and os.listdir(a.out) and not a.overwrite:
        print(f"ERROR: {a.out} ya existe; use --check o --overwrite", file=sys.stderr)
        return 2
    os.makedirs(a.out, exist_ok=True)
    for name, content in files.items():
        with open(os.path.join(a.out, name), "w", encoding="utf-8", newline="\n") as fh:
            fh.write(content)
    print(json.dumps({k: stats[k] for k in ("units_total", "unit_types", "excluded_v1_units", "merged_continuations",
                                            "multi_page_units", "chars")}, indent=1))
    print(json.dumps(report["checks"] | {"failures": len(report["failures"])}, indent=1)[:3000])
    print("ACEPTADA" if report["accepted"] else "NO ACEPTADA (ver validation_report.json)")
    return 0 if report["accepted"] else 1


if __name__ == "__main__":
    sys.exit(main())
