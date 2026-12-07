"""M9a - Ingesta estructural Padre-Hijo de los documentos del manifiesto multifuente (capa 1: Datos y Corpus).

Lee los PDF declarados en config/corpus_manifest.json (verifica antes su SHA-256) y genera en
data/derived/parent_child_v1/:

- parents.jsonl   un padre por articulo / seccion titulada (modo "headings") o por pagina-caso (modo "page",
                  p. ej. las diapositivas de la guia explicativa: el texto, las etiquetas y el grafico de una
                  diapositiva quedan en el mismo padre). Las tablas nunca se parten.
- children.jsonl  hijos por inciso / parrafo. Heredan hierarchy_path y la sancion del padre.
- indices.json    hijo -> padre, etiqueta -> padres, padres por documento.
- bm25_index.json estadisticas BM25 de los hijos (texto + ruta jerarquica + palabras clave ES/EN/JP).
- page_coverage.json, boilerplate.json, stats.json, build_meta.json
- children.faiss + dense_meta.json solo con --build-dense (modelo local all-MiniLM-L6-v2, sin red).

Todo es estructural: encabezados por estilo tipografico y numeracion, referencias cruzadas por regex, palabras
clave desde src/domain_lexicon.py. No hay reglas por documento, pagina o texto legal concreto.
"""

import argparse
import hashlib
import json
import math
import os
import re
import sys
import unicodedata
from collections import Counter, defaultdict

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
for _p in (ROOT, os.path.join(ROOT, "src")):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import corpus_manifest as cm  # noqa: E402
import domain_lexicon as lex  # noqa: E402

BUILDER_VERSION = "parent_child_builder/1.0.0"
OUT_REL = os.path.join("data", "derived", "parent_child_v1")

# Parametros estructurales (caracteres y proporciones de pagina; no dependen del documento).
CHILD_TARGET = 700          # a partir de aqui una vineta o un parrafo nuevo abre otro hijo
CHILD_MAX = 1600            # a partir de aqui cualquier fin de frase abre otro hijo
PARA_MIN = 120              # un parrafo nuevo abre hijo si el actual ya tiene este tamano
HEADING_SIZE_RATIO = 1.12   # cuerpo de letra minimo (respecto del texto base) para ser encabezado
HEADING_MAX_CHARS = 160
BOLD_HEADING_MAX_CHARS = 90
BOILERPLATE_MIN_PAGES = 3
BOILERPLATE_RATIO = 0.2
POS_BUCKET = 15.0           # puntos PDF para agrupar posiciones repetidas (cabeceras, pies, plantillas)
DIAGRAM_MIN_AREA = 0.015    # fraccion de la pagina
FULL_PAGE_AREA = 0.85
USEFUL_PAGE_MIN_CHARS = 20
KEYWORDS_PER_LANG = 20
BM25_K1 = 1.5
BM25_B = 0.75

_WS = re.compile(r"\s+")
_DIGITS = re.compile(r"\d")
_TOC = re.compile(r"(?:\.\s?){4,}\s*\d{0,4}\s*$")
_PAGE_NO = re.compile(r"^(?:page\s*[-–]?\s*)?\d{1,3}(?:\s*(?:of|/)\s*\d{1,3})?$", re.I)
_LIST_MARKER = re.compile(r"^(?:\(?[a-z]\)|\(?[ivx]{1,4}\)|\d{1,3}[.)]|[-–•·▪�*])$", re.I)
_CLAUSE = re.compile(r"^(?:\(?\d{1,3}[.)]|\d{1,3}(?:\.\d{1,3})+\.?)(?:\s+\S|$)")
_ITEM = re.compile(r"^(?:\(?[a-z]\)|\(?[ivx]{1,4}\)|[-–•·▪�*])(?:\s|$)", re.I)
_TERMINAL = re.compile(r"[.!?;:)\]\"”’]$")
_SENTENCE_END = re.compile(r"[.!?;]$")
_LABEL = re.compile(
    r"^(?:(?P<word>Article|Art\.|Appendix|Annex|Chapter|Section|Decision|Case|Clause)\s+)?"
    r"(?P<num>[A-Z]?\d{1,3}(?:\s?\.\s?\d{1,3})*[a-z]?|[IVXLC]{1,6}(?=\.)|[A-Z](?=\s?[.:]))\s?[.:]?(?=\s|$)")
_ROMAN = re.compile(r"^[IVXLC]{1,6}$")
_REF = re.compile(
    r"\b(?P<kind>Articles?|Art\.|Appendix|Appendices|Annex(?:es)?|Clauses?|Sections?|Chapters?|Decisions?)"
    r"\s+(?P<labels>[A-Z]?\d{1,3}(?:\s?\.\s?\d{1,3})*(?:\s?(?:,|and|to|-|–)\s?[A-Z]?\d{1,3}(?:\s?\.\s?\d{1,3})*)*"
    r"|[A-Z]\b)")
_REF_LABEL = re.compile(r"[A-Z]?\d{1,3}(?:\s?\.\s?\d{1,3})*|^[A-Z]$")
_TOKEN = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")
_STOP = frozenset("""a an the of to in on at by for with from and or not no be is are was were been this that these those
it its as if than then there their they he she his her him we our you your which who whom what when where while shall
will would should may might must can could do does did has have had into onto over under also any all each other such
same per via about after before during within without between""".split())


def sha256_text(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def clean_text(text):
    out = []
    for ch in unicodedata.normalize("NFC", text):
        if "" <= ch <= "":
            ch = "•"
        out.append(ch)
    return _WS.sub(" ", "".join(out)).strip()


def norm_label(label):
    return re.sub(r"\s*\.\s*", ".", label.strip()).strip(".") if label else None


# --------------------------------------------------------------------------------------------- lectura del PDF

def _area(b):
    return max(0.0, b[2] - b[0]) * max(0.0, b[3] - b[1])


def _overlap(a, b):
    x = max(0.0, min(a[2], b[2]) - max(a[0], b[0]))
    y = max(0.0, min(a[3], b[3]) - max(a[1], b[1]))
    return x * y


def _pos_key(text_or_tag, bbox):
    return (text_or_tag, round(bbox[0] / POS_BUCKET), round(bbox[1] / POS_BUCKET))


def _merge_row(lines):
    """Une fragmentos de una misma linea visual (mismo bloque, misma altura, contiguos en x)."""
    merged = []
    for ln in lines:
        prev = merged[-1] if merged else None
        if (prev is not None and prev["block"] == ln["block"]
                and abs((prev["y0"] + prev["y1"]) / 2 - (ln["y0"] + ln["y1"]) / 2) < 0.5 * (ln["y1"] - ln["y0"])
                and ln["x0"] >= prev["x1"] - 2):
            gap = ln["x0"] - prev["x1"]
            sep = "" if gap < 0.15 * ln["size"] else " "
            prev["text"] = clean_text(prev["text"] + sep + ln["text"])
            prev["x1"] = ln["x1"]
            prev["chars"] += ln["chars"]
            prev["bold_chars"] += ln["bold_chars"]
            prev["size"] = max(prev["size"], ln["size"]) if ln["chars"] > 2 else prev["size"]
            continue
        merged.append(ln)
    return merged


def read_pdf(path):
    """Paginas con lineas (texto, posicion, estilo), tablas, imagenes y grupos de dibujo vectorial."""
    import fitz
    pages = []
    with fitz.open(path) as doc:
        for page in doc:
            width, height = page.rect.width, page.rect.height
            raw = page.get_text("dict")
            lines, images = [], []
            for bi, block in enumerate(raw["blocks"]):
                if block.get("type") == 1:
                    images.append(tuple(block["bbox"]))
                    continue
                for line in block.get("lines", []):
                    spans = [s for s in line["spans"] if s["text"].strip()]
                    if not spans:
                        continue
                    text = clean_text("".join(s["text"] for s in line["spans"]))
                    if not text:
                        continue
                    chars = sum(len(s["text"].strip()) for s in spans)
                    bold = sum(len(s["text"].strip()) for s in spans if s["flags"] & 16 or "bold" in s["font"].lower())
                    main = max(spans, key=lambda s: len(s["text"].strip()))
                    x0, y0, x1, y1 = line["bbox"]
                    lines.append({"text": text, "x0": x0, "y0": y0, "x1": x1, "y1": y1,
                                  "size": round(main["size"], 1), "chars": chars, "bold_chars": bold,
                                  "block": f"{page.number + 1}-{bi}"})
            try:
                tables = [tuple(t.bbox) for t in page.find_tables().tables]
            except Exception:  # noqa: BLE001 - la deteccion de tablas es opcional
                tables = []
            try:
                drawings = [tuple(r) for r in page.cluster_drawings()]
            except Exception:  # noqa: BLE001
                drawings = []
            merged = _merge_row(lines)
            for ln in merged:
                ln["bold"] = ln["bold_chars"] >= 0.6 * max(1, ln["chars"])
            pages.append({"page": page.number + 1, "width": width, "height": height, "lines": merged,
                          "tables": tables, "images": images, "drawings": drawings})
    return pages


# --------------------------------------------------------------------------------------------- clasificacion

def classify_pages(pages):
    """Marca cada linea: content / boilerplate / toc; tablas reales; diagramas por pagina."""
    n = len(pages)
    threshold = max(BOILERPLATE_MIN_PAGES, math.ceil(BOILERPLATE_RATIO * n))
    line_pages, region_pages = defaultdict(set), defaultdict(set)
    for pg in pages:
        for ln in pg["lines"]:
            if len(ln["text"]) <= 120 and not _LIST_MARKER.match(ln["text"]):
                line_pages[_pos_key(_DIGITS.sub("#", ln["text"].lower()), (ln["x0"], ln["y0"]))].add(pg["page"])
        for kind in ("tables", "images", "drawings"):
            for bbox in pg[kind]:
                region_pages[_pos_key(kind, bbox) + (round(bbox[2] / POS_BUCKET), round(bbox[3] / POS_BUCKET))].add(
                    pg["page"])
    repeated = {k for k, v in line_pages.items() if len(v) >= threshold}
    template = {k for k, v in region_pages.items() if len(v) >= threshold}
    boilerplate = Counter()

    for pg in pages:
        h = pg["height"]
        page_area = pg["width"] * h
        for ln in pg["lines"]:
            key = _pos_key(_DIGITS.sub("#", ln["text"].lower()), (ln["x0"], ln["y0"]))
            in_band = ln["y1"] <= 0.12 * h or ln["y0"] >= 0.9 * h
            if key in repeated or (in_band and _PAGE_NO.match(ln["text"])):
                ln["kind"] = "boilerplate"
                boilerplate[_DIGITS.sub("#", ln["text"])] += 1
            elif _TOC.search(ln["text"]) and len(ln["text"]) > 8:
                ln["kind"] = "toc"
            else:
                ln["kind"] = "content"
            ln["table"] = None

        def region_key(kind, bbox):
            return _pos_key(kind, bbox) + (round(bbox[2] / POS_BUCKET), round(bbox[3] / POS_BUCKET))

        real_tables = []
        for bbox in pg["tables"]:
            if region_key("tables", bbox) in template:
                continue
            inside = [ln for ln in pg["lines"] if ln["kind"] == "content" and _center_in(ln, bbox)]
            if inside:
                real_tables.append(bbox)
        for ti, bbox in enumerate(real_tables):
            for ln in pg["lines"]:
                if ln["kind"] == "content" and ln["table"] is None and _center_in(ln, bbox):
                    ln["table"] = f"{pg['page']}-T{ti}"
        pg["real_tables"] = real_tables

        diagrams = []
        for kind in ("images", "drawings"):
            for bbox in pg[kind]:
                frac = _area(bbox) / page_area if page_area else 0
                if region_key(kind, bbox) in template or frac < DIAGRAM_MIN_AREA or frac >= FULL_PAGE_AREA:
                    continue
                if any(_overlap(bbox, t) >= 0.5 * _area(bbox) for t in pg["tables"]):
                    continue
                if any(_overlap(bbox, d) >= 0.8 * min(_area(bbox), _area(d)) for d in diagrams):
                    continue
                diagrams.append(bbox)
        pg["diagrams"] = diagrams
        content = [ln for ln in pg["lines"] if ln["kind"] == "content"]
        chars = sum(len(ln["text"]) for ln in content)
        if chars >= USEFUL_PAGE_MIN_CHARS:
            pg["status"] = "useful"
        elif any(ln["kind"] == "toc" for ln in pg["lines"]):
            pg["status"] = "toc"
        elif pg["lines"]:
            pg["status"] = "boilerplate_only" if not content else "near_empty"
        else:
            pg["status"] = "empty"
    return {"repeated_line_patterns": sorted(boilerplate.items(), key=lambda kv: -kv[1]),
            "threshold_pages": threshold}


def _center_in(ln, bbox):
    cx, cy = (ln["x0"] + ln["x1"]) / 2, (ln["y0"] + ln["y1"]) / 2
    return bbox[0] - 1 <= cx <= bbox[2] + 1 and bbox[1] - 1 <= cy <= bbox[3] + 1


# --------------------------------------------------------------------------------------------- encabezados

def body_size(pages):
    sizes = Counter()
    for pg in pages:
        for ln in pg["lines"]:
            if ln["kind"] == "content" and ln["table"] is None:
                sizes[ln["size"]] += len(ln["text"])
    return sizes.most_common(1)[0][0] if sizes else 10.0


def _heading_candidate(ln, base):
    t = ln["text"]
    if ln["kind"] != "content" or ln["table"] is not None or len(t) > HEADING_MAX_CHARS:
        return False
    if not re.search(r"[A-Za-z0-9]", t) or t[0].islower() or t.endswith(","):
        return False
    return ln["size"] >= base * HEADING_SIZE_RATIO or (ln["bold"] and ln["size"] >= base * 0.95)


def _accept_bold_group(text):
    """Encabezado en negrita del tamano del texto: numerado, en mayusculas, pregunta o titulo corto."""
    if _LABEL.match(text):
        return True
    letters = [c for c in text if c.isalpha()]
    if letters and sum(c.isupper() for c in letters) >= 0.8 * len(letters):
        return True
    return text.endswith("?") or (len(text) <= BOLD_HEADING_MAX_CHARS and not _SENTENCE_END.search(text))


def detect_headings(pages):
    """Agrupa lineas consecutivas de encabezado del mismo estilo; asigna nivel por tamano de letra."""
    base = body_size(pages)
    flat = [(pg["page"], ln) for pg in pages for ln in pg["lines"] if ln["kind"] == "content"]
    groups, i = [], 0
    while i < len(flat):
        page, ln = flat[i]
        if not _heading_candidate(ln, base):
            i += 1
            continue
        members = [ln]
        j = i + 1
        while (j < len(flat) and len(members) < 3 and flat[j][0] == page
               and flat[j][1]["size"] == ln["size"] and flat[j][1]["bold"] == ln["bold"]
               and flat[j][1]["kind"] == "content" and flat[j][1]["table"] is None
               and len(flat[j][1]["text"]) <= HEADING_MAX_CHARS
               and (not _LABEL.match(flat[j][1]["text"]) or _LABEL.fullmatch(members[-1]["text"]))):
            members.append(flat[j][1])
            j += 1
        text = clean_text(" ".join(m["text"] for m in members))
        larger = ln["size"] >= base * HEADING_SIZE_RATIO
        if larger or _accept_bold_group(text):
            groups.append({"members": members, "text": text, "size": ln["size"], "bold": ln["bold"]})
            for m in members:
                m["heading"] = True
            members[0]["heading_group"] = len(groups) - 1
        i = j
    sizes = sorted({g["size"] for g in groups}, reverse=True)
    for g in groups:
        g["level"] = sizes.index(g["size"]) + (0.5 if not g["bold"] and g["size"] < base * HEADING_SIZE_RATIO else 0)
        m = _LABEL.match(g["text"])
        g["label"] = None
        if m and m.group("num"):
            num = norm_label(m.group("num"))
            g["label"] = f"{m.group('word').rstrip('.')} {num}" if m.group("word") in ("Decision", "Case") else num
            if _ROMAN.match(num):  # partes en numeros romanos: contienen los articulos arabigos del mismo estilo
                g["level"] -= 0.25
    return base, groups


def _is_prefix(parent_label, child_label):
    return bool(parent_label and child_label and child_label.startswith(parent_label + "."))


# --------------------------------------------------------------------------------------------- secciones

def build_sections(pages, groups, mode, doc_title):
    """Secciones (futuros padres): lista de lineas de contenido + encabezado + ruta jerarquica."""
    sections = []
    if mode == "page":
        for pg in pages:
            content = [ln for ln in pg["lines"] if ln["kind"] == "content"]
            if not content:
                if pg["diagrams"] and sections:  # pagina solo grafica: se une al caso anterior
                    sections[-1].setdefault("extra_pages", []).append(pg["page"])
                continue
            titled = [ln for ln in content if ln.get("heading")] or content
            top = max(titled, key=lambda ln: (ln["size"], -ln["y0"]))
            heading = top["text"]
            gi = top.get("heading_group")
            if gi is not None:
                heading = groups[gi]["text"]
            m = _LABEL.match(heading)
            label = norm_label(m.group("num")) if m and m.group("word") in ("Decision", "Case") else None
            label = f"{m.group('word')} {label}" if label else f"page {pg['page']}"
            sections.append({"heading": heading, "label": label, "lines": [dict(ln, page=pg["page"]) for ln in content],
                             "hierarchy_path": [doc_title, heading]})
        return sections

    stack, pending, current = [], [], None

    def path():
        return [doc_title] + [g["text"] for g in stack]

    for pg in pages:
        if pg["diagrams"] and not any(ln["kind"] == "content" for ln in pg["lines"]):
            # pagina solo grafica: pertenece a la seccion en curso (o a la ultima cerrada)
            target = current if current is not None else (sections[-1] if sections else None)
            if target is not None:
                target.setdefault("extra_pages", []).append(pg["page"])
            continue
        for ln in pg["lines"]:
            if ln["kind"] != "content":
                continue
            item = dict(ln, page=pg["page"])
            gi = ln.get("heading_group")
            if gi is not None:
                g = groups[gi]
                level = g["level"]
                if current is not None and current["has_body"]:
                    sections.append(current)
                    current = None
                elif current is not None and sections and current.get("level", -1) > level:
                    # encabezado menor sin cuerpo seguido de uno mayor (pie de figura, rotulo): cierra el anterior
                    sections[-1]["lines"].extend(current["lines"])
                    current = None
                while stack and (stack[-1]["level"] > level or
                                 (stack[-1]["level"] == level and not _is_prefix(stack[-1]["label"], g["label"]))):
                    stack.pop()
                eff = dict(g, level=(stack[-1]["level"] + 0.01) if stack and stack[-1]["level"] >= level else level)
                stack.append(eff)
                pending.extend(current["lines"] if current is not None else [])
                current = {"heading": g["text"], "label": g["label"], "lines": pending + [item],
                           "hierarchy_path": path(), "has_body": False, "level": level, "extra_pages": []}
                pending = []
                continue
            if ln.get("heading"):  # linea 2..n de un grupo de encabezado
                current["lines"].append(item)
                current["hierarchy_path"] = path()
                continue
            if current is None:
                current = {"heading": doc_title, "label": None, "lines": [], "hierarchy_path": [doc_title],
                           "has_body": False, "level": -1, "extra_pages": []}
            current["lines"].append(item)
            current["has_body"] = True
    if current is not None:
        if current["has_body"] or not sections:
            sections.append(current)
        else:  # encabezados finales sin cuerpo: se anaden al ultimo padre para no perder texto
            sections[-1]["lines"].extend(current["lines"])
    return sections


# --------------------------------------------------------------------------------------------- hijos

def _items(lines):
    """Todas las lineas de una tabla forman un elemento atomico (en la posicion de su primera linea, aunque el
    orden de lectura las intercale con otras); el resto, una linea por elemento."""
    items, table_item = [], {}
    for ln in lines:
        t = ln["table"]
        if t is not None and t in table_item:
            table_item[t]["lines"].append(ln)
            continue
        item = {"table": t, "lines": [ln], "block": ln["block"], "heading": bool(ln.get("heading"))}
        if t is not None:
            table_item[t] = item
        items.append(item)
    return items


def _size(lines):
    return sum(len(ln["text"]) + 1 for ln in lines)


def split_children(lines):
    """Hijos por inciso / parrafo. Nunca se corta una frase ni una tabla."""
    children, cur, cur_has_table = [], [], False
    for item in _items(lines):
        first = item["lines"][0]["text"]
        if cur:
            prev = cur[-1]
            prev_text = prev["text"]
            lead_in = prev_text.endswith(":")
            only_heading = all(ln.get("heading") for ln in cur)
            closed = bool(_TERMINAL.search(prev_text))
            size = _size(cur)
            if item["table"] is not None:
                new = not lead_in and not only_heading
            elif first[:1].islower():  # continuacion de frase: nunca abre hijo
                new = False
            elif cur_has_table:
                new = True
            elif only_heading or lead_in:
                new = False
            elif _CLAUSE.match(first) and closed:
                new = True
            elif _ITEM.match(first):
                new = size >= CHILD_TARGET
            elif prev["block"] != item["block"]:
                new = closed and size >= PARA_MIN
            else:
                new = size >= CHILD_MAX and bool(_SENTENCE_END.search(prev_text)) and not first[:1].islower()
            if new:
                children.append(cur)
                cur, cur_has_table = [], False
        cur.extend(item["lines"])
        cur_has_table = cur_has_table or item["table"] is not None
    if cur:
        children.append(cur)
    return children


# --------------------------------------------------------------------------------------------- metadatos

def _alternation(terms):
    terms = sorted({t for t in terms if t}, key=len, reverse=True)
    return re.compile(r"(?<![a-z0-9-])(" + "|".join(re.escape(t) for t in terms) + r")(?![a-z0-9-])")


class KeywordTagger:
    """Palabras clave ES/EN/JP derivadas de src/domain_lexicon.py."""

    def __init__(self):
        self.jp_variant = {}
        for canon, entry in lex.JAPANESE_TERMS.items():
            for v in [canon] + list(entry.get("variants", [])):
                for form in {v, v.replace("-", ""), v.replace("-", " ")}:
                    self.jp_variant[form.lower()] = canon
            for trig in entry.get("en_triggers", []):
                self.jp_variant.setdefault(trig.lower(), canon)
        self.en_to_es = defaultdict(set)
        en_terms = set()
        for es, en in lex.SPANISH_TO_ENGLISH_SYNONYMS.items():
            parts = en.lower().split()
            if not parts or es.lower() in parts:
                continue
            primary = parts[0]
            if primary in self.jp_variant or len(primary) < 4 or primary in _STOP:
                continue
            self.en_to_es[primary].add(es)
            en_terms.add(primary)
        for lemmas in lex.ONTOLOGY_CANONICAL_LEMMAS_EN.values():
            for lemma in lemmas:
                if len(lemma) >= 4 and lemma.lower() not in _STOP:
                    en_terms.add(lemma.lower())
        en_terms -= set(self.jp_variant)
        self.jp_re = _alternation(self.jp_variant)
        self.en_re = _alternation(en_terms)

    def tag(self, text):
        low = text.lower()
        jp, en, es = [], [], []

        def add(lst, value):
            if value and value not in lst and len(lst) < KEYWORDS_PER_LANG:
                lst.append(value)

        for m in self.jp_re.finditer(low):
            canon = self.jp_variant[m.group(1)]
            add(jp, canon)
            entry = lex.JAPANESE_TERMS[canon]
            for t in entry.get("en", []):
                add(en, t)
            for t in entry.get("es", []):
                add(es, t)
        for m in self.en_re.finditer(low):
            term = m.group(1)
            add(en, term)
            for e in sorted(self.en_to_es.get(term, ())):
                add(es, e)
        return {"es": es, "en": en, "jp": jp}


class SanctionTagger:
    def __init__(self):
        self.variant = {v.lower(): canon for canon, vs in lex.SANCTION_TERMS.items() for v in vs}
        self.order = list(lex.SANCTION_TERMS)
        self.re = _alternation(self.variant)

    def terms(self, text):
        found = {self.variant[m.group(1)] for m in self.re.finditer(text.lower())}
        return [c for c in self.order if c in found]

    def parent_sanction(self, heading, text):
        head = self.terms(heading or "")
        if head:
            return {"primary": head[0], "terms": head, "source": "heading"}
        body = self.terms(text)
        if body:
            return {"primary": body[0], "terms": body, "source": "text"}
        return {"primary": None, "terms": [], "source": None}


def find_cross_references(text, doc_id, alias_map):
    """Referencias estructurales (Article / Appendix / Clause ...) y menciones a otros documentos del manifiesto."""
    refs, seen = [], set()
    matches = list(_REF.finditer(text))
    for i, m in enumerate(matches):
        kind = m.group("kind").rstrip("s.").lower()
        kind = {"art": "article", "appendice": "appendix", "annexe": "annex"}.get(kind, kind)
        stop = min(m.end() + 90, matches[i + 1].start() if i + 1 < len(matches) else len(text))
        window = text[m.end():stop]  # el documento citado debe aparecer antes de la siguiente referencia
        target_doc = doc_id
        for alias, adoc in alias_map:
            idx = window.find(alias)
            if idx != -1 and not re.search(r"[.;]\s", window[:idx]):
                target_doc = adoc
                break
        for raw in _REF_LABEL.findall(m.group("labels")):
            label = norm_label(raw)
            if label and kind in ("decision", "case"):
                label = f"{kind.capitalize()} {label}"
            key = (kind, label, target_doc)
            if label and key not in seen:
                seen.add(key)
                refs.append({"raw": m.group(0).strip(), "type": kind, "target_label": label,
                             "target_doc_id": target_doc, "cross_document": target_doc != doc_id})
    for alias, adoc in alias_map:
        if adoc != doc_id and re.search(r"(?<![A-Za-z])" + re.escape(alias) + r"(?![A-Za-z])", text):
            key = ("document", None, adoc)
            if key not in seen:
                seen.add(key)
                refs.append({"raw": alias, "type": "document", "target_label": None, "target_doc_id": adoc,
                             "cross_document": True})
    return refs


def diagram_info(pages_by_no, page_numbers):
    count = sum(len(pages_by_no[p]["diagrams"]) for p in page_numbers)
    return {"has_diagram": count > 0, "diagram_count": count,
            "diagram_pages": [p for p in page_numbers if pages_by_no[p]["diagrams"]]}


# --------------------------------------------------------------------------------------------- documento

def ingest_document(doc, root, tagger, sanctions, alias_map, pages=None):
    path = cm.document_path(doc, root)
    pages = pages if pages is not None else read_pdf(path)
    boiler = classify_pages(pages)
    _, groups = detect_headings(pages)
    sections = build_sections(pages, groups, doc.get("segmentation", "headings"), doc["title"])
    pages_by_no = {pg["page"]: pg for pg in pages}
    parents, children = [], []
    doc_id = doc["doc_id"]
    for si, sec in enumerate(sections, 1):
        pid = f"{doc_id}::P{si:04d}"
        child_lines = split_children(sec["lines"])
        child_texts = ["\n".join(ln["text"] for ln in cl) for cl in child_lines]
        parent_text = "\n".join(child_texts)
        parent_pages = sorted({ln["page"] for ln in sec["lines"]} | set(sec.get("extra_pages", [])))
        sanction = sanctions.parent_sanction(sec["heading"], parent_text)
        tables = sorted({ln["table"] for ln in sec["lines"] if ln["table"]})
        parent = {
            "chunk_id": pid, "chunk_type": "parent", "doc_id": doc_id, "authority_level": doc["authority_level"],
            "label": sec["label"], "heading": sec["heading"], "hierarchy_path": sec["hierarchy_path"],
            "pages": parent_pages, "page_start": parent_pages[0], "page_end": parent_pages[-1],
            "text": parent_text, "text_sha256": sha256_text(parent_text), "char_len": len(parent_text),
            "has_table": bool(tables), "table_count": len(tables), "table_ids": tables, "sanction": sanction,
            "child_ids": [], "source_sha256": doc["sha256"],
        }
        parent.update(diagram_info(pages_by_no, parent_pages))
        offset = 0
        refs_all, seen_refs = [], set()
        for ci, (cl, ctext) in enumerate(zip(child_lines, child_texts), 1):
            cid = f"{pid}::C{ci:03d}"
            cpages = sorted({ln["page"] for ln in cl})
            first = next((ln["text"] for ln in cl if not ln.get("heading")), cl[0]["text"])
            m = _CLAUSE.match(first) or _ITEM.match(first)
            clause = norm_label(re.sub(r"[()]", "", m.group(0).split()[0])) if m else None
            if clause and not re.search(r"[A-Za-z0-9]", clause):
                clause = None
            qualified = clause
            if clause and sec["label"] and "." not in clause and not clause.startswith(sec["label"]):
                qualified = f"{sec['label']}-{clause}"
            refs = find_cross_references(ctext, doc_id, alias_map)
            for r in refs:
                k = (r["type"], r["target_label"], r["target_doc_id"])
                if k not in seen_refs:
                    seen_refs.add(k)
                    refs_all.append(dict(r))
            ctables = sorted({ln["table"] for ln in cl if ln["table"]})
            child = {
                "chunk_id": cid, "chunk_type": "child", "parent_id": pid, "doc_id": doc_id,
                "authority_level": doc["authority_level"], "ordinal": ci, "clause_label": clause,
                "qualified_label": qualified, "parent_label": sec["label"], "parent_heading": sec["heading"],
                "hierarchy_path": list(sec["hierarchy_path"]), "inherited_sanction": dict(sanction),
                "sanction_mentions": sanctions.terms(ctext), "pages": cpages,
                "char_start": offset, "char_end": offset + len(ctext),
                "text": ctext, "text_sha256": sha256_text(ctext), "char_len": len(ctext),
                "is_table": bool(ctables), "table_count": len(ctables), "table_ids": ctables,
                "cross_references": refs, "search_keywords": tagger.tag(ctext + "\n" + sec["heading"]),
            }
            child.update(diagram_info(pages_by_no, cpages))
            offset += len(ctext) + 1
            children.append(child)
            parent["child_ids"].append(cid)
        parent["cross_references"] = refs_all
        parent["search_keywords"] = tagger.tag(parent_text)
        parents.append(parent)
    coverage = []
    assigned = defaultdict(list)
    for c in children:
        for p in c["pages"]:
            assigned[p].append(c["chunk_id"])
    for pg in pages:
        content = [ln for ln in pg["lines"] if ln["kind"] == "content"]
        coverage.append({"page": pg["page"], "status": pg["status"], "content_lines": len(content),
                         "content_chars": sum(len(ln["text"]) for ln in content),
                         "boilerplate_lines": [ln["text"] for ln in pg["lines"] if ln["kind"] == "boilerplate"],
                         "toc_lines": sum(1 for ln in pg["lines"] if ln["kind"] == "toc"),
                         "tables": len(pg["real_tables"]), "diagram_count": len(pg["diagrams"]),
                         "child_ids": assigned.get(pg["page"], [])})
    return parents, children, coverage, boiler


def resolve_references(parents, children, primary_doc_id=None):
    """Resuelve target_label contra las etiquetas de padres e hijos del documento destino.

    Una referencia sin documento explicito que no se resuelve en su propio documento (no primario) se intenta en
    el documento de nivel 1: resolution INFERIDA_PRIMARIA, target_doc_id del primario e inferred_target=True.
    """
    by_label = defaultdict(list)
    child_by_label = defaultdict(list)
    for p in parents:
        if p["label"]:
            by_label[(p["doc_id"], p["label"])].append(p["chunk_id"])
    for c in children:
        for lab in {c["clause_label"], c["qualified_label"]}:
            if lab and "." in lab or (lab and "-" in lab):
                child_by_label[(c["doc_id"], lab)].append(c["chunk_id"])
    labels_by_doc = defaultdict(list)
    for (doc, lab), ids in by_label.items():
        labels_by_doc[doc].append((lab, ids))

    def resolve(ref):
        doc, lab = ref["target_doc_id"], ref["target_label"]
        if ref["type"] == "document" or not lab:
            ref.update(resolution="DOCUMENTO", resolved_parent_ids=[], resolved_child_ids=[])
            return
        exact = by_label.get((doc, lab), [])
        kids = child_by_label.get((doc, lab), [])
        if exact or kids:
            ref.update(resolution="RESUELTA", resolved_parent_ids=exact[:5],
                       resolved_child_ids=kids[:5])
            return
        letter = re.fullmatch(r"[A-Z]", lab)
        prefix = [i for l, ids in labels_by_doc[doc]
                  if l.startswith(lab + ".") or (letter and re.match(lab + r"\d", l)) for i in ids]
        if prefix:
            ref.update(resolution="PREFIJO", resolved_parent_ids=sorted(prefix)[:5], resolved_child_ids=[])
            return
        container = [(l, ids) for l, ids in labels_by_doc[doc] if lab.startswith(l + ".")]
        if container:
            best = max(container, key=lambda x: len(x[0]))
            ref.update(resolution="CONTENEDOR", resolved_parent_ids=best[1][:5], resolved_child_ids=[])
            return
        ref.update(resolution="NO_RESUELTA", resolved_parent_ids=[], resolved_child_ids=[])

    def resolve_with_fallback(ref, own_doc):
        ref["inferred_target"] = False
        resolve(ref)
        if (ref["resolution"] == "NO_RESUELTA" and primary_doc_id and own_doc != primary_doc_id
                and not ref["cross_document"]):
            probe = dict(ref, target_doc_id=primary_doc_id)
            resolve(probe)
            if probe["resolution"] != "NO_RESUELTA":
                ref.update(probe, resolution="INFERIDA_PRIMARIA", inferred_target=True,
                           inferred_from=probe["resolution"])

    for c in children:
        for r in c["cross_references"]:
            resolve_with_fallback(r, c["doc_id"])
            r["self_reference"] = c["parent_id"] in r["resolved_parent_ids"]
    for p in parents:
        for r in p["cross_references"]:
            resolve_with_fallback(r, p["doc_id"])
            r["self_reference"] = p["chunk_id"] in r["resolved_parent_ids"]


# --------------------------------------------------------------------------------------------- indices

def tokenize(text):
    return [t for t in _TOKEN.findall(unicodedata.normalize("NFKD", text.lower()).encode("ascii", "ignore").decode())
            if t not in _STOP and len(t) > 1]


def bm25_document_text(child):
    kw = child["search_keywords"]
    return " ".join([" ".join(child["hierarchy_path"][1:]), child["text"]] + kw["en"] + kw["es"] + kw["jp"])


def build_bm25(children):
    docs = [tokenize(bm25_document_text(c)) for c in children]
    df, postings = Counter(), defaultdict(list)
    for i, toks in enumerate(docs):
        tf = Counter(toks)
        for term, n in sorted(tf.items()):
            df[term] += 1
            postings[term].append([i, n])
    lengths = [len(d) for d in docs]
    return {"k1": BM25_K1, "b": BM25_B, "doc_ids": [c["chunk_id"] for c in children], "doc_len": lengths,
            "avgdl": (sum(lengths) / len(lengths)) if lengths else 0.0, "n_docs": len(docs),
            "df": dict(sorted(df.items())), "postings": dict(sorted(postings.items())),
            "tokenizer": "lower + NFKD ascii + [a-z0-9-] + stopwords EN"}


def bm25_scores(index, query):
    n, avgdl = index["n_docs"], index["avgdl"] or 1.0
    scores = defaultdict(float)
    for term in set(tokenize(query)):
        df = index["df"].get(term)
        if not df:
            continue
        idf = math.log(1 + (n - df + 0.5) / (df + 0.5))
        for doc, tf in index["postings"][term]:
            dl = index["doc_len"][doc]
            scores[doc] += idf * tf * (index["k1"] + 1) / (tf + index["k1"] * (1 - index["b"] + index["b"] * dl / avgdl))
    return sorted(((index["doc_ids"][d], s) for d, s in scores.items()), key=lambda x: -x[1])


def build_indices(parents, children):
    label_to_parents = defaultdict(lambda: defaultdict(list))
    for p in parents:
        if p["label"]:
            label_to_parents[p["doc_id"]][p["label"]].append(p["chunk_id"])
    return {
        "child_to_parent": {c["chunk_id"]: c["parent_id"] for c in children},
        "parent_children": {p["chunk_id"]: p["child_ids"] for p in parents},
        "label_to_parents": {d: dict(v) for d, v in label_to_parents.items()},
        "doc_parents": {d: [p["chunk_id"] for p in parents if p["doc_id"] == d]
                        for d in dict.fromkeys(p["doc_id"] for p in parents)},
        "authority_level": {p["doc_id"]: p["authority_level"] for p in parents},
    }


def dense_text(child):
    return " > ".join(child["hierarchy_path"][1:]) + "\n" + child["text"]


def build_dense(children, out_dir, embedder=None):
    """Matriz densa + indice FAISS (producto interno sobre vectores normalizados). Modelo local, sin red."""
    import faiss
    import numpy as np
    model_name = getattr(embedder, "model_name", None)
    if embedder is None:
        sys.path.insert(0, os.path.join(ROOT, "scripts"))
        from build_clean_units import EMBEDDING_MODEL, find_tokenizer_file
        from sentence_transformers import SentenceTransformer
        embedder = SentenceTransformer(os.path.dirname(find_tokenizer_file()), local_files_only=True)
        model_name = EMBEDDING_MODEL
    texts = [dense_text(c) for c in children]
    matrix = np.asarray(embedder.encode(texts, batch_size=32, normalize_embeddings=True), dtype=np.float32)
    index = faiss.IndexFlatIP(matrix.shape[1])
    index.add(matrix)
    faiss.write_index(index, os.path.join(out_dir, "children.faiss"))
    meta = {"model": model_name, "metric": "inner_product", "normalized": True, "dim": int(matrix.shape[1]),
            "n": int(matrix.shape[0]), "doc_ids": [c["chunk_id"] for c in children],
            "embed_text": "ruta jerarquica sin el titulo del documento + salto de linea + texto del hijo",
            "children_texts_sha256": sha256_text("\n".join(c["text_sha256"] for c in children))}
    _write_json(os.path.join(out_dir, "dense_meta.json"), meta)
    return meta


# --------------------------------------------------------------------------------------------- salida

def _write_json(path, obj):
    with open(path, "w", encoding="utf-8", newline="\n") as fh:
        json.dump(obj, fh, ensure_ascii=False, indent=1, sort_keys=False)
        fh.write("\n")


def _write_jsonl(path, rows):
    with open(path, "w", encoding="utf-8", newline="\n") as fh:
        for row in rows:
            fh.write(json.dumps(row, ensure_ascii=False, sort_keys=True) + "\n")


def build(root=ROOT, out_dir=None, manifest=None, doc_ids=None, dense=False, embedder=None, verbose=True):
    manifest = manifest if manifest is not None else cm.load_manifest(cm.manifest_path(root))
    report = cm.verify_manifest(manifest, root)
    bad = [r for r in report["documents"] if r["status"] != cm.STATUS_OK
           and (doc_ids is None or r["doc_id"] in doc_ids)]
    if bad:
        raise cm.CorpusIntegrityError("documentos que no coinciden con el manifiesto: " +
                                      ", ".join(f"{r['doc_id']}={r['status']}" for r in bad))
    out_dir = out_dir or os.path.join(root, OUT_REL)
    os.makedirs(out_dir, exist_ok=True)
    tagger, sanctions = KeywordTagger(), SanctionTagger()
    alias_map = sorted(((a, d["doc_id"]) for d in manifest["documents"] for a in d.get("aliases", [])),
                       key=lambda x: -len(x[0]))
    parents, children, coverage, boilerplate = [], [], {}, {}
    for doc in manifest["documents"]:
        if doc_ids is not None and doc["doc_id"] not in doc_ids:
            continue
        if verbose:
            print(f"[M9a] {doc['doc_id']}: leyendo {doc['path']}", flush=True)
        p, c, cov, boil = ingest_document(doc, root, tagger, sanctions, alias_map)
        parents += p
        children += c
        coverage[doc["doc_id"]] = cov
        boilerplate[doc["doc_id"]] = boil
    resolve_references(parents, children, cm.primary_document(manifest)["doc_id"])
    stats = compute_stats(manifest, parents, children, coverage)
    _write_jsonl(os.path.join(out_dir, "parents.jsonl"), parents)
    _write_jsonl(os.path.join(out_dir, "children.jsonl"), children)
    _write_json(os.path.join(out_dir, "indices.json"), build_indices(parents, children))
    _write_json(os.path.join(out_dir, "bm25_index.json"), build_bm25(children))
    _write_json(os.path.join(out_dir, "page_coverage.json"), coverage)
    _write_json(os.path.join(out_dir, "boilerplate.json"), boilerplate)
    _write_json(os.path.join(out_dir, "stats.json"), stats)
    _write_json(os.path.join(out_dir, "build_meta.json"), {
        "builder_version": BUILDER_VERSION, "manifest": cm.MANIFEST_REL.replace(os.sep, "/"),
        "documents": {d["doc_id"]: d["sha256"] for d in manifest["documents"]
                      if doc_ids is None or d["doc_id"] in doc_ids},
        "params": {"CHILD_TARGET": CHILD_TARGET, "CHILD_MAX": CHILD_MAX, "PARA_MIN": PARA_MIN,
                   "HEADING_SIZE_RATIO": HEADING_SIZE_RATIO, "BOILERPLATE_RATIO": BOILERPLATE_RATIO,
                   "DIAGRAM_MIN_AREA": DIAGRAM_MIN_AREA},
        "relation_to_official": "Capa derivada: texto literal de los PDF oficiales segmentado; no es fuente normativa.",
        "build_command": "python scripts/build_parent_child_index.py" + (" --build-dense" if dense else ""),
    })
    if dense:
        build_dense(children, out_dir, embedder)
    return {"parents": parents, "children": children, "coverage": coverage, "stats": stats, "out_dir": out_dir}


def compute_stats(manifest, parents, children, coverage):
    per_doc = {}
    for doc in manifest["documents"]:
        did = doc["doc_id"]
        if did not in coverage:
            continue
        ps = [p for p in parents if p["doc_id"] == did]
        cs = [c for c in children if c["doc_id"] == did]
        cov = coverage[did]
        useful = [pg for pg in cov if pg["status"] == "useful"]
        refs = [r for c in cs for r in c["cross_references"]]
        per_doc[did] = {
            "authority_level": doc["authority_level"], "pages": len(cov), "useful_pages": len(useful),
            "useful_pages_covered": sum(1 for pg in useful if pg["child_ids"]),
            "parents": len(ps), "children": len(cs),
            "child_chars_mean": round(sum(c["char_len"] for c in cs) / len(cs), 1) if cs else 0,
            "child_chars_max": max((c["char_len"] for c in cs), default=0),
            "parent_chars_max": max((p["char_len"] for p in ps), default=0),
            "tables": sum(pg["tables"] for pg in cov), "parents_with_table": sum(1 for p in ps if p["has_table"]),
            "diagram_pages": sum(1 for pg in cov if pg["diagram_count"]),
            "diagrams": sum(pg["diagram_count"] for pg in cov),
            "chunks_with_diagram": sum(1 for c in cs if c["has_diagram"]),
            "parents_with_sanction": sum(1 for p in ps if p["sanction"]["primary"]),
            "cross_references": len(refs),
            "cross_references_resolved": sum(1 for r in refs if r["resolution"] in ("RESUELTA", "PREFIJO", "CONTENEDOR")),
            "cross_references_inferred_primary": sum(1 for r in refs if r["resolution"] == "INFERIDA_PRIMARIA"),
            "illustrated_pages_indexed": sum(1 for pg in cov if pg["diagram_count"] and
                                             any(pg["page"] in p["pages"] for p in ps)),
            "cross_document_references": sum(1 for r in refs if r["cross_document"]),
            "children_with_keywords": sum(1 for c in cs if any(c["search_keywords"].values())),
        }
    return {"documents": per_doc, "totals": {"parents": len(parents), "children": len(children)}}


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--out", default=None, help="directorio de salida (por defecto %s)" % OUT_REL)
    ap.add_argument("--doc", action="append", help="limitar a estos doc_id (repetible)")
    ap.add_argument("--build-dense", action="store_true", help="genera children.faiss con el modelo local")
    a = ap.parse_args(argv)
    result = build(out_dir=a.out, doc_ids=a.doc, dense=a.build_dense)
    print(json.dumps(result["stats"], ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
