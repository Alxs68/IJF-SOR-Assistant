"""Canal de recuperacion Padre-Hijo (M9b; capa 2: Recuperacion Hibrida).

Busca en los hijos de data/derived/parent_child_v1 (BM25 + denso por producto interno, equivalente a
children.faiss IndexFlatIP), sube al padre completo y expande sus cross_references ya resueltas en la ingesta.

- Padres del documento de nivel 1 (SOR): se proyectan sobre los pasajes SOR del corpus (mismas paginas y mismo
  encabezado), de modo que la evidencia, las citas y el visor siguen trabajando con passage_id.
- Padres de nivel 2 y 3 (guia explicativa, reglamentos complementarios): se devuelven aparte como contexto
  auxiliar con su authority_level; nunca se convierten en evidencia SOR.

Todo es estructural: no hay articulos, paginas ni textos fijos. Solo datos derivados, sin LLM ni red.

M10a - recuperacion estratificada y bilingue:
- Estratos por rol documental (tabla unica de corpus_manifest.level_role): PRIMARIA (roles decisorios, el SOR) y
  COMPLEMENTARIA (DOCTRINA_INTERPRETATIVA, REGLAMENTO_COMPLEMENTARIO). Los hijos se puntuan UNA vez (BM25 + denso);
  el top por canal y la fusion RRF se hacen dentro de cada estrato, asi el SOR no desplaza a los complementarios.
- Admision de complementarios por pertinencia: similitud del padre >= max(PC_COMP_ALPHA * mejor similitud SOR,
  PC_COMP_MIN_SIM) (coseno denso; sin vectores, BM25 relativo). Hasta K_comp (3; 5 en consultas amplias). Si
  ninguno es pertinente, la lista auxiliar queda vacia.
- Variantes de consulta (query_variants): tecnica EN, original ES, proyeccion ES->EN con domain_lexicon (lexicas)
  y variantes conceptuales EN (lemas canonicos de los dominios disparados) para el canal denso, que solo lee ingles.
  La original ES y las conceptuales solo ordenan el estrato COMPLEMENTARIO (salvan la brecha de vocabulario entre
  documentos); el estrato SOR recibe la tecnica EN y la proyeccion ES<->EN (en DEV las cuatro juntas desplazaban un
  pasaje SOR del top-5). La admision densa compara ambos estratos con el mismo conjunto de variantes.
"""

import hashlib
import json
import math
import os
import re
import threading
import unicodedata
from collections import defaultdict
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

import numpy as np

try:
    from src import corpus_manifest, domain_lexicon
    from src.decision_integrity import EXCEPTION_MARKER, sentence_spans
except ImportError:
    import corpus_manifest
    import domain_lexicon
    from decision_integrity import EXCEPTION_MARKER, sentence_spans

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PARENT_CHILD_DIR = os.path.join(PROJECT_ROOT, "data", "derived", "parent_child_v1")
DENSE_MATRIX = "children_dense.npy"
DENSE_META = "dense_meta.json"

PC_K_RRF = 60
PC_TOP_CHILDREN = 30        # hijos por canal (BM25 y denso)
PC_TOP_PARENTS = 8          # padres ganadores que aportan puntuacion y remisiones
PC_REF_PROPAGATION = 0.5    # fraccion de la puntuacion del padre que recibe cada padre al que remite
PC_REF_DEPTH = 1            # saltos de remision (2 en consultas multievento amplias)
PC_DENSE_MIN = 0.15
PC_AUX_TOP = 3              # padres de nivel 2-3 devueltos como contexto auxiliar
PC_AUX_MAX_CHARS = 2400     # recorte del texto auxiliar (el padre completo sigue en parents.jsonl)
# M11b: ventana de un padre auxiliar largo (> PC_WINDOW_MIN_WORDS palabras, o mas largo que PC_AUX_MAX_CHARS): en lugar
# del principio del padre se entrega el encabezado, el hijo que lo admitio, las oraciones de excepcion del resto del
# padre y, si caben, los hijos contiguos; todo en orden del documento y dentro de PC_WINDOW_MAX_CHARS.
PC_WINDOW_MIN_WORDS = int(os.environ.get("PC_WINDOW_MIN_WORDS", "600"))
PC_WINDOW_MAX_CHARS = int(os.environ.get("PC_WINDOW_MAX_CHARS", "1200"))
PC_WINDOW_GAP = "[…]"

# M10a: estratos y admision de complementarios (calibrado offline en DEV, ver .agents/HANDOFF.md)
STRATUM_PRIMARY = "PRIMARIA"
STRATUM_COMPLEMENTARY = "COMPLEMENTARIA"
PC_COMP_ALPHA = 0.70        # similitud minima relativa a la mejor similitud SOR
PC_COMP_MIN_SIM = 0.50      # coseno minimo absoluto (all-MiniLM-L6-v2). DEV: 34/62 respondibles con complementario,
                            # fuera de dominio 1 de 50 candidatos (heel hook IBJJF, 0.504); sin el minimo, 26
PC_COMP_MIN_BM25 = 2.0      # sin vectores: BM25 minimo absoluto del mejor hijo complementario
PC_CONCEPT_LEMMAS = 8       # lemas canonicos por dominio en la variante conceptual
PC_CONCEPT_DOMAINS = 2      # dominios (los de mas disparos) que generan variante conceptual

_TOKEN = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")
STOPWORDS = frozenset("""a an the of to in on at by for with from and or not no be is are was were been this that these those
it its as if than then there their they he she his her him we our you your which who whom what when where while shall
will would should may might must can could do does did has have had into onto over under also any all each other such
same per via about after before during within without between""".split())
_WS = re.compile(r"\s+")
_DOTS = re.compile(r"\s*\.\s*(?=\d)")


def parent_child_enabled() -> bool:
    """RRE_PARENT_CHILD (1 por defecto). 0 desactiva el canal."""
    return os.environ.get("RRE_PARENT_CHILD", "1").strip().lower() not in ("0", "false", "no", "off")


def tokenize(text: str) -> List[str]:
    """Tokenizador compartido por la ingesta (bm25_index.json) y la consulta."""
    plain = unicodedata.normalize("NFKD", (text or "").lower()).encode("ascii", "ignore").decode()
    return [t for t in _TOKEN.findall(plain) if t not in STOPWORDS and len(t) > 1]


def bm25_term_scores(index: Dict[str, Any], terms: Iterable[str]) -> Dict[str, Dict[int, float]]:
    """Contribucion BM25 de cada termino a cada hijo (indice de fila): se calcula una vez y se suma por estrato."""
    n, avgdl = index["n_docs"], index["avgdl"] or 1.0
    k1, b = index["k1"], index["b"]
    out: Dict[str, Dict[int, float]] = {}
    for term in set(terms):
        df = index["df"].get(term)
        if not df:
            continue
        idf = math.log(1 + (n - df + 0.5) / (df + 0.5))
        out[term] = {doc: idf * tf * (k1 + 1) / (tf + k1 * (1 - b + b * index["doc_len"][doc] / avgdl))
                     for doc, tf in index["postings"][term]}
    return out


def _sum_terms(index: Dict[str, Any], term_scores: Dict[str, Dict[int, float]],
               terms: Iterable[str]) -> List[Tuple[str, float]]:
    scores: Dict[int, float] = defaultdict(float)
    for term in set(terms):
        for doc, s in term_scores.get(term, {}).items():
            scores[doc] += s
    return sorted(((index["doc_ids"][d], s) for d, s in scores.items()), key=lambda x: (-x[1], x[0]))


def bm25_scores(index: Dict[str, Any], query: str) -> List[Tuple[str, float]]:
    """(chunk_id, puntuacion BM25) en orden descendente."""
    terms = tokenize(query)
    return _sum_terms(index, bm25_term_scores(index, terms), terms)


def _norm(text: str) -> str:
    return _WS.sub(" ", _DOTS.sub(".", (text or "").replace("�", " ").lower())).strip()


def _read_jsonl(path: str) -> List[Dict[str, Any]]:
    with open(path, "r", encoding="utf-8") as fh:
        return [json.loads(line) for line in fh if line.strip()]


# ---------------------------------------------------------------------------- M10a: variantes bilingues de consulta
def _fold(text: str) -> str:
    return unicodedata.normalize("NFKD", (text or "").lower()).encode("ascii", "ignore").decode()


def _has_phrase(folded: str, phrase: str) -> bool:
    return bool(phrase) and re.search(r"(?<![a-z0-9])" + re.escape(phrase) + r"(?![a-z0-9])", folded) is not None


_lexicon_cache: Optional[Tuple[Dict[str, str], List[Tuple[str, str, str]], Dict[str, List[str]]]] = None


def _lexicon():
    """Tablas de domain_lexicon normalizadas (sin tildes): token ES->EN, disparadores por dominio, lemas EN."""
    global _lexicon_cache
    if _lexicon_cache is None:
        def flat(v):
            return " ".join(map(str, v)) if isinstance(v, (list, tuple)) else str(v)
        tokens = {_fold(k): flat(v) for k, v in domain_lexicon.SPANISH_TO_ENGLISH_SYNONYMS.items()}
        triggers = [(_fold(t), flat(v), dom) for dom, table in domain_lexicon.ONTOLOGY_SPANISH_TRIGGERS.items()
                    for t, v in table.items()]
        lemmas = {dom: [str(x) for x in vals] for dom, vals in domain_lexicon.ONTOLOGY_CANONICAL_LEMMAS_EN.items()}
        _lexicon_cache = (tokens, triggers, lemmas)
    return _lexicon_cache


def project_es_en(text: str) -> Tuple[List[str], List[str]]:
    """Proyeccion ES<->EN con domain_lexicon: terminos EN (tokens y disparadores) y dominios disparados, del mas
    disparado al menos (disparadores ES y lemas EN cuentan igual)."""
    tokens, triggers, lemmas = _lexicon()
    folded = _fold(text)
    terms: List[str] = [tokens[t] for t in _TOKEN.findall(folded) if t in tokens]
    hits: Dict[str, int] = defaultdict(int)
    for trig, value, dom in triggers:
        if _has_phrase(folded, trig):
            terms.append(value)
            hits[dom] += 1
    for dom, vals in lemmas.items():
        hits_dom = sum(1 for lemma in vals if _has_phrase(folded, _fold(lemma)))
        if hits_dom:
            hits[dom] += hits_dom
    return list(dict.fromkeys(terms)), sorted(hits, key=lambda d: (-hits[d], d))


def query_variants(query_en: str, query_es: Optional[str] = None) -> List[Dict[str, Any]]:
    """Variantes de la consulta para el canal Padre-Hijo. lexical: entra en la union BM25; dense: se codifica para
    el canal denso (all-MiniLM-L6-v2 solo lee ingles, por eso la original ES es solo lexica).
    - technical_en: consulta tecnica en ingles (lexica + densa).
    - original_es: consulta original del usuario (lexica; solo estrato complementario: sus terminos ES coinciden con
      las etiquetas ES de los hijos SOR y desplazaban pasajes pertinentes, p. ej. Art. 14.2).
    - lexicon_en: proyeccion ES<->EN de ambas con domain_lexicon (lexica + densa).
    - concept_en:<dominio>: consulta tecnica + lemas canonicos EN de los dominios disparados (densa): acerca la
      expresion coloquial al vocabulario normativo sin traducir palabra por palabra. Solo estrato complementario.
    'strata' (opcional) limita los estratos que ordena una variante (lexica o densa); sin el, todos."""
    query_en = (query_en or "").strip()
    query_es = (query_es or "").strip()
    variants = [{"name": "technical_en", "text": query_en, "lexical": True, "dense": True}]
    if query_es and _fold(query_es) != _fold(query_en):
        variants.append({"name": "original_es", "text": query_es, "lexical": True, "dense": False,
                         "strata": [STRATUM_COMPLEMENTARY]})
    terms_es, dom_es = project_es_en(query_es) if query_es else ([], [])
    terms_en, dom_en = project_es_en(query_en)
    projection = " ".join(dict.fromkeys(terms_es + terms_en))
    if projection and _fold(projection) != _fold(query_en):
        variants.append({"name": "lexicon_en", "text": projection, "lexical": True, "dense": True})
    lemmas = _lexicon()[2]
    for dom in list(dict.fromkeys(dom_es + dom_en))[:PC_CONCEPT_DOMAINS]:
        concepts = ", ".join(lemmas.get(dom, [])[:PC_CONCEPT_LEMMAS])
        if concepts:
            variants.append({"name": "concept_en:" + dom.lower(), "text": f"{query_en} ({concepts})",
                             "lexical": False, "dense": True, "strata": [STRATUM_COMPLEMENTARY]})
    return variants


def stratum_for_level(level: Any, manifest: Optional[Dict[str, Any]] = None) -> str:
    """Estrato de un nivel de autoridad segun la tabla unica de roles: PRIMARIA si el rol es decisorio. Sin tabla
    (manifiesto 1.0 o ausente) solo el nivel 1 es primario, como en la ingesta."""
    entry = corpus_manifest.level_role(level, manifest) if manifest else None
    if entry is not None:
        return STRATUM_PRIMARY if entry.get("decisive") else STRATUM_COMPLEMENTARY
    return STRATUM_PRIMARY if level == 1 else STRATUM_COMPLEMENTARY


def _load_role_manifest() -> Optional[Dict[str, Any]]:
    try:
        return corpus_manifest.load_manifest()
    except (OSError, ValueError, corpus_manifest.CorpusIntegrityError):
        return None


class ParentChildIndex:
    """Hijos, padres, BM25 y matriz densa de la capa Padre-Hijo (datos compartidos por proceso)."""

    def __init__(self, base_dir: str = PARENT_CHILD_DIR):
        self.base_dir = base_dir
        self.parents = {p["chunk_id"]: p for p in _read_jsonl(os.path.join(base_dir, "parents.jsonl"))}
        children = _read_jsonl(os.path.join(base_dir, "children.jsonl"))
        self.children = {c["chunk_id"]: c for c in children}
        self.child_order = [c["chunk_id"] for c in children]
        with open(os.path.join(base_dir, "bm25_index.json"), "r", encoding="utf-8") as fh:
            self.bm25 = json.load(fh)
        if self.bm25.get("doc_ids") != self.child_order:
            raise ValueError("bm25_index.json no esta alineado con children.jsonl")
        self.dense, self.dense_source = self._load_dense()
        primary = [p["doc_id"] for p in self.parents.values() if p["authority_level"] == 1]
        self.primary_doc_id = primary[0] if primary else None
        # M10a: estrato y rol de cada padre (tabla unica de roles del manifiesto); filas de hijos por estrato/padre.
        manifest = _load_role_manifest()
        self.parent_stratum: Dict[str, str] = {}
        self.parent_role: Dict[str, Optional[str]] = {}
        for pid, p in self.parents.items():
            self.parent_stratum[pid] = stratum_for_level(p["authority_level"], manifest)
            entry = corpus_manifest.level_role(p["authority_level"], manifest) if manifest else None
            self.parent_role[pid] = (entry or {}).get("role")
        rows_by_stratum: Dict[str, List[int]] = defaultdict(list)
        rows_by_parent: Dict[str, List[int]] = defaultdict(list)
        for i, cid in enumerate(self.child_order):
            pid = self.children[cid]["parent_id"]
            rows_by_stratum[self.parent_stratum[pid]].append(i)
            rows_by_parent[pid].append(i)
        self.stratum_rows = {st: np.asarray(rows, dtype=np.int64) for st, rows in rows_by_stratum.items()}
        self.stratum_members = {st: {self.child_order[i] for i in rows} for st, rows in rows_by_stratum.items()}
        self.parent_rows = {pid: np.asarray(rows, dtype=np.int64) for pid, rows in rows_by_parent.items()}

    def _load_dense(self):
        mpath, meta_path = os.path.join(self.base_dir, DENSE_MATRIX), os.path.join(self.base_dir, DENSE_META)
        if not (os.path.isfile(mpath) and os.path.isfile(meta_path)):
            return None, "sin_matriz_densa"
        with open(meta_path, "r", encoding="utf-8") as fh:
            meta = json.load(fh)
        expected = hashlib.sha256("\n".join(self.children[c]["text_sha256"] for c in self.child_order)
                                  .encode("utf-8")).hexdigest()
        matrix = np.load(mpath)
        if meta.get("doc_ids") != self.child_order or matrix.shape[0] != len(self.child_order) \
                or meta.get("children_texts_sha256") != expected:
            return None, "matriz_densa_desactualizada"
        return matrix.astype(np.float32), "precalculada"

    def project_to_passages(self, passages_by_id: Dict[str, Any]) -> Dict[str, List[str]]:
        """Padre SOR -> pasajes del corpus en sus paginas; si el encabezado del padre aparece en alguno, solo esos."""
        by_page: Dict[int, List[Tuple[str, str]]] = defaultdict(list)
        for pid, p in passages_by_id.items():
            page = p.get("pdf_page_index")
            if isinstance(page, int):
                by_page[page].append((pid, _norm(p.get("text_original") or "")))
        out: Dict[str, List[str]] = {}
        for cid, parent in self.parents.items():
            if parent["doc_id"] != self.primary_doc_id:
                continue
            cands = [(pid, txt) for pg in parent["pages"] for pid, txt in by_page.get(pg, [])]
            head = _norm(parent.get("heading") or "")
            with_head = [pid for pid, txt in cands if head and head in txt]
            out[cid] = sorted(dict.fromkeys(with_head or [pid for pid, _ in cands]))
        return out

    def score_children(self, lexical_query: Any, query_embeddings: Sequence[Any] = ()):
        """M10a: puntuacion de TODOS los hijos una sola vez. lexical_query: texto comun a todos los estratos o
        {estrato: texto}; cada termino se puntua una sola vez y cada estrato suma los suyos. Devuelve
        ({estrato: BM25 ordenado}, matriz de similitudes hijos x variantes densas o None)."""
        per_stratum = (lexical_query if isinstance(lexical_query, dict)
                       else {st: lexical_query for st in self.stratum_rows})
        terms = {st: tokenize(text) for st, text in per_stratum.items()}
        term_scores = bm25_term_scores(self.bm25, [t for ts in terms.values() for t in ts])
        bm = {st: _sum_terms(self.bm25, term_scores, ts) for st, ts in terms.items()}
        sims = None
        if self.dense is not None and len(query_embeddings):
            sims = self.dense @ np.stack([np.asarray(q, dtype=np.float32) for q in query_embeddings], axis=1)
        return bm, sims

    def rank_strata(self, bm: Dict[str, List[Tuple[str, float]]], sims: Optional[np.ndarray],
                    columns: Optional[Dict[str, List[int]]] = None) -> Dict[str, List[Tuple[str, float]]]:
        """M10a: top por canal y fusion RRF dentro de cada estrato (las puntuaciones ya estan calculadas).
        columns: variantes densas (columnas de sims) que ordenan cada estrato; sin el, todas."""
        out: Dict[str, List[Tuple[str, float]]] = {}
        for st, rows in self.stratum_rows.items():
            members = self.stratum_members[st]
            lexical = [(cid, s) for cid, s in bm.get(st, []) if cid in members][:PC_TOP_CHILDREN]
            dense: List[Tuple[str, float]] = []
            cols = None if columns is None else columns.get(st, [])
            best = None if sims is None or cols == [] else (sims if cols is None else sims[:, cols]).max(axis=1)
            if best is not None and len(rows):
                order = rows[np.argsort(-best[rows], kind="stable")][:PC_TOP_CHILDREN]
                dense = [(self.child_order[int(i)], float(best[i])) for i in order if best[i] > PC_DENSE_MIN]
            scores: Dict[str, float] = {}
            for ranking in (lexical, dense):
                for rank, (cid, _s) in enumerate(ranking, 1):
                    scores[cid] = scores.get(cid, 0.0) + 1.0 / (PC_K_RRF + rank)
            out[st] = sorted(scores.items(), key=lambda x: (-x[1], x[0]))
        return out

    def ref_targets(self, parent_id: str) -> List[str]:
        out = []
        for ref in self.parents[parent_id].get("cross_references") or []:
            if ref.get("type") == "document":
                continue
            out.extend(t for t in ref.get("resolved_parent_ids") or [] if t in self.parents)
        return list(dict.fromkeys(out))

    def parent_context(self, parent_id: str, score: float = 0.0, reasons: Iterable[str] = (),
                       with_text: bool = True) -> Dict[str, Any]:
        p = self.parents[parent_id]
        ctx = {"chunk_id": parent_id, "doc_id": p["doc_id"], "authority_level": p["authority_level"],
               "label": p.get("label"), "heading": p.get("heading"), "hierarchy_path": p.get("hierarchy_path"),
               "pages": p.get("pages"), "has_diagram": p.get("has_diagram", False),
               "score": round(float(score), 6), "reasons": list(reasons)}
        if with_text:
            text = p.get("text") or ""
            ctx["text"] = text if len(text) <= PC_AUX_MAX_CHARS else text[:PC_AUX_MAX_CHARS].rsplit("\n", 1)[0]
            ctx["text_truncated"] = len(text) > PC_AUX_MAX_CHARS
        return ctx

    def window_text(self, parent_id: str, child_id: str, max_chars: int = None) -> Optional[str]:
        """Ventana del padre centrada en 'child_id' (M11b). None si el padre es corto o el hijo no le pertenece."""
        p = self.parents.get(parent_id) or {}
        text = p.get("text") or ""
        if len(text.split()) <= PC_WINDOW_MIN_WORDS and len(text) <= PC_AUX_MAX_CHARS:
            return None
        ids = [c for c in p.get("child_ids") or [] if c in self.children]
        if child_id not in ids:
            return None
        budget = PC_WINDOW_MAX_CHARS if max_chars is None else max_chars
        k = ids.index(child_id)
        texts = [(self.children[c].get("text") or "").strip() for c in ids]
        heading = (p.get("heading") or "").strip()
        # (posicion en el documento, prioridad, texto); el encabezado va primero y el hijo admitido siempre entra.
        cands = [(k, 1, texts[k])]
        if heading and heading.lower() not in texts[k].lower():
            cands.append((-1, 0, heading))
        for j, t in enumerate(texts):
            if j != k:
                cands += [(j + i / 1000.0, 2, t[a:b].strip()) for i, (a, b) in enumerate(sentence_spans(t))
                          if EXCEPTION_MARKER.search(t[a:b])]
        cands += [(j, 3, texts[j]) for j in (k - 1, k + 1) if 0 <= j < len(ids)]
        chosen, used = {}, 0
        for pos, _prio, t in sorted(cands, key=lambda c: (c[1], abs(c[0] - k))):
            if not t or any(t in s for s in chosen.values()):
                continue
            if chosen and used + len(t) > budget:
                continue
            chosen[pos], used = t, used + len(t) + 1
        parts, prev = [], None
        for pos in sorted(chosen):
            if prev is not None and int(pos) - int(prev) > 1:
                parts.append(PC_WINDOW_GAP)
            parts.append(chosen[pos])
            prev = pos
        if int(prev) < len(ids) - 1:
            parts.append(PC_WINDOW_GAP)
        out = "\n".join(parts)
        return out if len(out) < len(text) else None


class ParentChildChannel:
    """Canal ligado a un corpus de pasajes SOR: proyeccion padre -> pasajes y busqueda."""

    def __init__(self, index: ParentChildIndex, passages_by_id: Dict[str, Any]):
        self.index = index
        self.parent_passages = index.project_to_passages(passages_by_id or {})
        self.passage_parents: Dict[str, List[str]] = defaultdict(list)
        for pid, pids in self.parent_passages.items():
            for passage_id in pids:
                self.passage_parents[passage_id].append(pid)

    def search(self, query: str, query_embeddings: Sequence[Any] = (), ref_depth: int = PC_REF_DEPTH,
               top_parents: int = PC_TOP_PARENTS, variants: Optional[Sequence[Dict[str, Any]]] = None,
               aux_top: int = PC_AUX_TOP) -> Dict[str, Any]:
        """Padres SOR ordenados (hijo -> padre, remisiones), pasajes SOR puntuados y contexto complementario admitido.

        variants: salida de query_variants(); las densas llevan 'embedding'. Sin variantes, la consulta es la unica
        variante lexica y query_embeddings son sus vectores (contrato M9b)."""
        idx = self.index
        if variants is None:
            variants = [{"name": "technical_en", "text": query, "lexical": True, "dense": True}]
        lexical_query = {st: " ".join(v["text"] for v in variants if v.get("lexical") and v.get("text")
                                      and st in (v.get("strata") or (st,))) for st in idx.stratum_rows}
        dense_vars = [v for v in variants if v.get("dense") and v.get("embedding") is not None]
        columns = None
        if dense_vars:
            dense_names, embeddings = [v["name"] for v in dense_vars], [v["embedding"] for v in dense_vars]
            columns = {st: [j for j, v in enumerate(dense_vars) if st in (v.get("strata") or (st,))]
                       for st in idx.stratum_rows}
        else:
            embeddings = list(query_embeddings or ())
            dense_names = (["technical_en", "lexicon_en"] + [f"technical_en#{i}" for i in range(2, len(embeddings))]
                           )[:len(embeddings)]
        bm, sims = idx.score_children(lexical_query, embeddings)
        best: Dict[str, Tuple[float, str]] = {}
        for ranking in idx.rank_strata(bm, sims, columns).values():
            for cid, score in ranking:
                pid = idx.children[cid]["parent_id"]
                if score > best.get(pid, (0.0, ""))[0]:
                    best[pid] = (score, cid)
        scores = {pid: s for pid, (s, _c) in best.items()}
        reasons: Dict[str, List[str]] = {pid: ["HIJO:" + c] for pid, (_s, c) in best.items()}
        frontier = sorted(scores, key=lambda p: (-scores[p], p))[:top_parents]
        for _depth in range(max(0, int(ref_depth))):
            # Cada padre remitido recibe la MAYOR propagacion de sus remitentes (no la suma: un padre muy citado no
            # debe superar por acumulacion a los que encontro la busqueda) y nunca supera a su remitente.
            gains: Dict[str, Tuple[float, str]] = {}
            for src in frontier:
                for tgt in idx.ref_targets(src):
                    gain = PC_REF_PROPAGATION * scores[src]
                    if tgt != src and gain > gains.get(tgt, (0.0, ""))[0]:
                        gains[tgt] = (gain, src)
            reached = [t for t in gains if t not in scores]
            for tgt, (gain, src) in gains.items():
                base = scores.get(tgt, 0.0)
                # La remision acerca el padre citado a su remitente, pero no lo pone por delante de el.
                scores[tgt] = max(base, min(base + gain, scores[src] * 0.999))
                reasons.setdefault(tgt, []).append("REMISION_DESDE:" + src)
            frontier = reached
        ranked = sorted(scores.items(), key=lambda x: (-x[1], x[0]))
        primary = [(p, s) for p, s in ranked if idx.parent_stratum[p] == STRATUM_PRIMARY][:top_parents]
        passage_scores: Dict[str, float] = {}
        for rank, (pid, _s) in enumerate(primary, 1):
            for passage_id in self.parent_passages.get(pid, []):
                passage_scores[passage_id] = max(passage_scores.get(passage_id, 0.0), 1.0 / (PC_K_RRF + rank))
        complementary = [(p, s) for p, s in ranked if idx.parent_stratum[p] == STRATUM_COMPLEMENTARY]
        auxiliary, admission = self._admit(complementary, reasons, bm, sims, variants, dense_names, aux_top)
        return {
            "parents": [dict(idx.parent_context(p, s, reasons[p], with_text=False),
                             passage_ids=self.parent_passages.get(p, [])) for p, s in primary],
            "passage_scores": passage_scores,
            "auxiliary": auxiliary,
            "admission": admission,
            "variants": [v["name"] for v in variants],
            "dense_source": idx.dense_source,
        }

    def _admit(self, complementary, reasons, bm, sims, variants, dense_names, aux_top):
        """Admision por pertinencia de los padres complementarios (ya ordenados por RRF de su estrato): similitud del
        mejor hijo >= max(PC_COMP_ALPHA * mejor similitud SOR, minimo absoluto). Lista vacia si ninguno la supera."""
        idx = self.index
        primary_rows = idx.stratum_rows.get(STRATUM_PRIMARY, np.zeros(0, dtype=np.int64))
        if sims is not None:
            basis, child_sim, floor = "dense", sims.max(axis=1), PC_COMP_MIN_SIM
        else:
            basis, child_sim, floor = "bm25", np.zeros(len(idx.child_order), dtype=np.float32), PC_COMP_MIN_BM25
            pos = {cid: i for i, cid in enumerate(idx.child_order)}
            for cid, s in (pair for st, ranking in bm.items() for pair in ranking
                           if pair[0] in idx.stratum_members.get(st, ())):
                child_sim[pos[cid]] = s
        best_primary = float(child_sim[primary_rows].max()) if len(primary_rows) else 0.0
        threshold = max(PC_COMP_ALPHA * best_primary, floor)
        info = {"basis": basis, "alpha": PC_COMP_ALPHA, "min_similarity": floor,
                "best_primary_similarity": round(best_primary, 4), "threshold": round(threshold, 4),
                "candidates": len(complementary)}
        admitted: List[Dict[str, Any]] = []
        for pid, score in complementary:
            rows = idx.parent_rows.get(pid)
            if rows is None or not len(rows):
                continue
            row = int(rows[int(np.argmax(child_sim[rows]))])
            similarity = float(child_sim[row])
            if similarity < threshold:
                continue
            ctx = idx.parent_context(pid, score, reasons.get(pid, ()))
            window = idx.window_text(pid, idx.child_order[row])
            if window:
                ctx.update(text=window, text_truncated=True, text_window=idx.child_order[row])
            ctx.update(stratum=STRATUM_COMPLEMENTARY, role=idx.parent_role.get(pid),
                       matched_variants=self._matched_variants(row, sims, threshold, variants, dense_names),
                       admission={"basis": basis, "similarity": round(similarity, 4),
                                  "threshold": round(threshold, 4), "relative_to_primary":
                                      round(similarity / best_primary, 4) if best_primary > 0 else None},
                       aux_ref=f"AUX-{len(admitted) + 1}")
            admitted.append(ctx)
            if len(admitted) >= max(0, int(aux_top)):
                break
        info["admitted"] = len(admitted)
        return admitted, info

    def _matched_variants(self, row, sims, threshold, variants, dense_names) -> List[str]:
        """Variantes que respaldan al hijo admitido: densas con similitud >= umbral, lexicas con terminos comunes."""
        child_tokens = set(tokenize(self.index.children[self.index.child_order[row]].get("text") or ""))
        matched = []
        for v in variants:
            if v.get("lexical") and child_tokens & set(tokenize(v.get("text") or "")):
                matched.append(v["name"])
        if sims is not None:
            matched += [name for j, name in enumerate(dense_names) if float(sims[row, j]) >= threshold]
        return list(dict.fromkeys(matched))

    def referenced_passages(self, passage_id: str) -> List[Tuple[str, str]]:
        """(pasaje SOR, padre origen) de los padres a los que remiten los padres del pasaje (cross_references)."""
        out: Dict[str, str] = {}
        for pid in self.passage_parents.get(passage_id, []):
            for tgt in self.index.ref_targets(pid):
                for target_passage in self.parent_passages.get(tgt, []):
                    if target_passage != passage_id:
                        out.setdefault(target_passage, tgt)
        return list(out.items())


_cache_lock = threading.Lock()
_cache: Dict[Tuple[str, Any], ParentChildIndex] = {}


def _signature(base_dir: str):
    sig = []
    for name in ("parents.jsonl", "children.jsonl", "bm25_index.json", DENSE_MATRIX):
        try:
            st = os.stat(os.path.join(base_dir, name))
            sig.append((st.st_mtime_ns, st.st_size))
        except FileNotFoundError:
            sig.append(None)
    return tuple(sig)


def load_index(base_dir: Optional[str] = None) -> ParentChildIndex:
    """Indice compartido por proceso; se renueva si cambian los archivos en disco."""
    base_dir = base_dir or os.environ.get("RRE_PARENT_CHILD_DIR", "").strip() or PARENT_CHILD_DIR
    key = (os.path.normcase(os.path.realpath(base_dir)), _signature(base_dir))
    with _cache_lock:
        idx = _cache.get(key)
        if idx is None:
            idx = ParentChildIndex(base_dir)
            for old in [k for k in _cache if k[0] == key[0]]:
                del _cache[old]
            _cache[key] = idx
        return idx


def build_channel(passages_by_id: Dict[str, Any], base_dir: Optional[str] = None) -> ParentChildChannel:
    return ParentChildChannel(load_index(base_dir), passages_by_id)
