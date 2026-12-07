"""Canal de recuperacion Padre-Hijo (M9b; capa 2: Recuperacion Hibrida).

Busca en los hijos de data/derived/parent_child_v1 (BM25 + denso por producto interno, equivalente a
children.faiss IndexFlatIP), sube al padre completo y expande sus cross_references ya resueltas en la ingesta.

- Padres del documento de nivel 1 (SOR): se proyectan sobre los pasajes SOR del corpus (mismas paginas y mismo
  encabezado), de modo que la evidencia, las citas y el visor siguen trabajando con passage_id.
- Padres de nivel 2 y 3 (guia explicativa, reglamentos complementarios): se devuelven aparte como contexto
  auxiliar con su authority_level; nunca se convierten en evidencia SOR.

Todo es estructural: no hay articulos, paginas ni textos fijos. Solo datos derivados, sin LLM ni red.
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


def bm25_scores(index: Dict[str, Any], query: str) -> List[Tuple[str, float]]:
    """(chunk_id, puntuacion BM25) en orden descendente."""
    n, avgdl = index["n_docs"], index["avgdl"] or 1.0
    k1, b = index["k1"], index["b"]
    scores: Dict[int, float] = defaultdict(float)
    for term in set(tokenize(query)):
        df = index["df"].get(term)
        if not df:
            continue
        idf = math.log(1 + (n - df + 0.5) / (df + 0.5))
        for doc, tf in index["postings"][term]:
            dl = index["doc_len"][doc]
            scores[doc] += idf * tf * (k1 + 1) / (tf + k1 * (1 - b + b * dl / avgdl))
    return sorted(((index["doc_ids"][d], s) for d, s in scores.items()), key=lambda x: (-x[1], x[0]))


def _norm(text: str) -> str:
    return _WS.sub(" ", _DOTS.sub(".", (text or "").replace("�", " ").lower())).strip()


def _read_jsonl(path: str) -> List[Dict[str, Any]]:
    with open(path, "r", encoding="utf-8") as fh:
        return [json.loads(line) for line in fh if line.strip()]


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

    def _dense_ranking(self, query_embeddings: Sequence[Any]) -> List[Tuple[str, float]]:
        if self.dense is None or not len(query_embeddings):
            return []
        sims = np.max(np.stack([self.dense @ np.asarray(q, dtype=np.float32) for q in query_embeddings]), axis=0)
        order = np.argsort(-sims, kind="stable")[:PC_TOP_CHILDREN]
        return [(self.child_order[int(i)], float(sims[i])) for i in order if sims[i] > PC_DENSE_MIN]

    def rank_children(self, query: str, query_embeddings: Sequence[Any] = ()) -> List[Tuple[str, float]]:
        scores: Dict[str, float] = {}
        for weight, ranking in ((1.0, bm25_scores(self.bm25, query)[:PC_TOP_CHILDREN]),
                                (1.0, self._dense_ranking(query_embeddings))):
            for rank, (cid, _s) in enumerate(ranking, 1):
                scores[cid] = scores.get(cid, 0.0) + weight / (PC_K_RRF + rank)
        return sorted(scores.items(), key=lambda x: (-x[1], x[0]))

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
               top_parents: int = PC_TOP_PARENTS) -> Dict[str, Any]:
        """Padres ordenados (hijo -> padre, remisiones), pasajes SOR puntuados y contexto auxiliar de nivel 2-3."""
        idx = self.index
        best: Dict[str, Tuple[float, str]] = {}
        for cid, score in idx.rank_children(query, query_embeddings):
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
        primary = [(p, s) for p, s in ranked if idx.parents[p]["authority_level"] == 1][:top_parents]
        passage_scores: Dict[str, float] = {}
        for rank, (pid, _s) in enumerate(primary, 1):
            for passage_id in self.parent_passages.get(pid, []):
                passage_scores[passage_id] = max(passage_scores.get(passage_id, 0.0), 1.0 / (PC_K_RRF + rank))
        auxiliary = [idx.parent_context(p, s, reasons[p]) for p, s in ranked
                     if idx.parents[p]["authority_level"] > 1][:PC_AUX_TOP]
        return {
            "parents": [dict(idx.parent_context(p, s, reasons[p], with_text=False),
                             passage_ids=self.parent_passages.get(p, [])) for p, s in primary],
            "passage_scores": passage_scores,
            "auxiliary": auxiliary,
            "dense_source": idx.dense_source,
        }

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
