"""
Reasoning Retrieval Engine (RRE) for IJF-SOR-Assistant
======================================================
Official Normative Corpus: IJF Sport and Organisation Rules (14 August 2026)

Key Architectural Pillars:
1. Dense Semantic Embeddings: 384-dimensional dense vectors (all-MiniLM-L6-v2) cached locally.
2. Sparse Lexical Scoring: Normalized exact term and phrase matching with normative stopword filtering.
3. Reciprocal Rank Fusion (RRF): Robust rank combination prioritizing evidence present in both channels.
4. Knowledge Graph Expansion: Context enrichment along verified cross-reference edges (112 edges).
5. Strict Abstention Filter: Immediate rejection of out-of-domain or ungrounded queries.
"""

import os
import re
import hashlib
import json
import math
from typing import List, Dict, Any, Optional
import numpy as np
from collections import Counter
import glob

from src.data_context import DataContext
from src.domain_lexicon import CLAUSE_TOKEN_CANONICAL, QUERY_META_WORDS, SPANISH_TO_ENGLISH_SYNONYMS, apply_term_glossary
from src.parent_child_retriever import (PC_AUX_TOP, PC_REF_DEPTH, build_channel, parent_child_enabled, query_variants,
                                         tokenize as pc_tokenize)
from src.normative_ontology import NormativeOntology, NormativeDomain
from src import normative_ontology as _onto
from src.passage_stitcher import PassageStitcher
from src.referee_command_disambiguator import RefereeCommandDisambiguator
from src.normative_semantic_ranker import NormativeSemanticRanker
from src.ood_detector import OODDetector
from src.negative_domain_anchor_scoring import NegativeDomainAnchorScorer, NegativeDomainResult

_CONFIG_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "config")


def _load_figure_section_map() -> Dict[str, List[str]]:
    """M14c: plantillas F1.3 -> pasajes sustantivos de la Seccion 2 (config/figure_section_map.json)."""
    with open(os.path.join(_CONFIG_DIR, "figure_section_map.json"), encoding="utf-8") as fh:
        data = json.load(fh)
    return {fig: list(entry.get("passages", [])) for fig, entry in data.get("figures", {}).items()}


FIGURE_SECTION_MAP = _load_figure_section_map()

# Domain-specific stopwords (English & Spanish functional words)
# R1 (auditoria de trazabilidad): reserva de los mejores pasajes de cada canal. Desactivada por defecto
# (RRE_CHANNEL_CHAMPIONS=1). Cuando la fusion RRF y los ajustes posteriores dejan fuera del paquete final el
# pasaje que un canal situa en cabeza (denso 1.o-2.o con similitud >= CH_DENSE_MIN, o TF-IDF 1.o), se incorpora
# sustituyendo a los ultimos del paquete (como maximo CH_MAX_ADD). Generica: no depende de la pregunta ni del pasaje.
CH_DENSE_TOP = 2
CH_DENSE_MIN = 0.55
CH_MAX_ADD = 2
CH_MIN_NET_CHARS = 100

_PDF_HEADER_ELEMENT_RE = re.compile(
    r"(?i)(?:sport\s+and\s+organisation\s+rules\s+of\s+the\s+international\s+judo\s+federation|\bpage\s*[-–—]\s*\d+\b)"
)

# Fragmentos KUN del sidecar desactivados en recuperación suplementaria por contradicción con el SOR 2026-08
DEACTIVATED_SUPPLEMENTARY_CHUNK_IDS = frozenset({
    "CHK-KUN-NEW-001-003",  # source_kun_id: KUN-0075 (KUN-NEW-001)
    "CHK-KUN-NEW-003-003",  # source_kun_id: KUN-0003 (KUN-NEW-003)
})
DEACTIVATED_SUPPLEMENTARY_KUN_IDS = frozenset({
    "KUN-0075",
    "KUN-0003",
})


def champion_net_text(text: str) -> str:
    """Devuelve el contenido neto de un fragmento descontando cabeceras repetidas y elementos del encabezado PDF."""
    cleaned = _PDF_HEADER_ELEMENT_RE.sub("", text or "")
    return re.sub(r"\s+", " ", cleaned).strip()


def channel_champions_enabled():
    return os.environ.get("RRE_CHANNEL_CHAMPIONS", "").strip() == "1"


STOPWORDS = {
    "de", "la", "el", "en", "y", "a", "los", "las", "un", "una", "por", "con", "para", "o",
    "the", "of", "and", "in", "to", "is", "for", "on", "by", "with", "at", "as", "from", "an",
    "how", "what", "when", "where", "why", "who", "which", "can", "could", "would", "should",
    "que", "cual", "cuales", "como", "donde", "cuando", "quien", "quienes",
    "se", "su", "sus", "del", "al", "formula", "son", "ocurre", "si", "durante", "corresponde", "accion", "acciones"
}
STOPWORDS |= QUERY_META_WORDS   # M18: palabras meta de la consulta (domain_lexicon)

# ---------------------------------------------------------------------------------------------------------------
# Recuperacion por unidades article_units_v2 (Mision 8C; RRE_UNIT_RETRIEVAL=1, desactivada por defecto).
# Canal adicional sobre las unidades normativas v2 (is_normative: H1.1 queda fuera) y sus ventanas de busqueda.
# Las unidades no se entregan ni se citan: su puntuacion se agrega a sus original_passage_ids y la evidencia sigue
# siendo el pasaje SOR. Las remisiones resueltas (cross_refs) propagan parte de la puntuacion a la unidad destino y
# las unidades alcanzadas con marcadores de excepcion reciben un ligero impulso. Sin reglas por articulo.
# ---------------------------------------------------------------------------------------------------------------
PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
UNIT_RETRIEVAL_DIR = os.path.join(PROJECT_ROOT, "data", "derived", "article_units_v2")
UNIT_DENSE_MATRIX = "unit_dense_embeddings.npy"       # opcional: si no existe se calcula con el backend activo
UNIT_DENSE_META = "unit_dense_embeddings_meta.json"   # doc_ids (orden de filas) y hashes de units/ventanas
UNIT_K_RRF = 60
UNIT_TOP_DOCS = 30            # documentos (unidades y ventanas) por canal
UNIT_TOP_UNITS = 8            # unidades ganadoras que aportan puntuacion a sus pasajes
UNIT_CHANNEL_WEIGHT = 1.0     # peso del canal de unidades en la fusion RRF de pasajes
UNIT_REF_PROPAGATION = 0.5    # fraccion de la puntuacion de una unidad ganadora que recibe cada unidad a la que remite
UNIT_EXCEPTION_BONUS = 1.10   # factor para unidades alcanzadas que contienen marcadores de excepcion
_UNIT_DOC_TOKEN_RE = re.compile(r"[a-zA-Z0-9_\-]+")


def unit_retrieval_enabled():
    return os.environ.get("RRE_UNIT_RETRIEVAL", "0").strip() == "1"


def _read_jsonl(path):
    """Filas del JSONL y sha256 del archivo con finales de linea LF (git puede convertirlos a CRLF en Windows)."""
    with open(path, "rb") as f:
        raw = f.read().replace(b"\r\n", b"\n")
    return [json.loads(line) for line in raw.decode("utf-8").splitlines() if line.strip()], hashlib.sha256(raw).hexdigest()


class UnitRetrievalIndex:
    """Indice lexico y denso de las unidades normativas v2 y sus ventanas; agrega su puntuacion a los pasajes SOR."""

    def __init__(self, units_dir: str, passages_by_id: Dict[str, Any], dense_model=None):
        self.units_dir = units_dir
        units, self.units_sha256 = _read_jsonl(os.path.join(units_dir, "units.jsonl"))
        self.units = {u["unit_id"]: u for u in units if u.get("is_normative") is True}
        self.non_normative_unit_ids = sorted(u["unit_id"] for u in units if u.get("is_normative") is not True)
        windows, self.windows_sha256 = _read_jsonl(os.path.join(units_dir, "search_windows.jsonl"))
        self.docs = [{"doc_id": u["unit_id"], "unit_id": u["unit_id"], "text": u["text"],
                      "embed_text": u["text"], "passage_ids": list(u["original_passage_ids"])}
                     for u in self.units.values()]
        for w in windows:
            parent = self.units.get(w["unit_id"])
            if parent is None:
                continue
            heading = parent.get("heading") or ""
            embed = w["text"] if w["char_start"] == 0 or not heading else heading + " " + w["text"]
            self.docs.append({"doc_id": w["window_id"], "unit_id": w["unit_id"], "text": w["text"],
                              "embed_text": embed, "passage_ids": list(w["original_passage_ids"])})
        unknown = sorted({pid for d in self.docs for pid in d["passage_ids"] if pid not in passages_by_id})
        if unknown:
            raise ValueError(f"article_units_v2 remite a pasajes que no estan en el corpus: {unknown[:5]}")
        self.window_count = len(self.docs) - len(self.units)
        self._build_sparse()
        self.dense_embeddings, self.dense_source = self._load_or_encode_dense(dense_model)

    def _build_sparse(self):
        """TF-IDF normalizado, con la misma formula que vector_index_candidate.json."""
        token_lists = [_UNIT_DOC_TOKEN_RE.findall(d["text"].lower()) for d in self.docs]
        df = Counter(t for tokens in token_lists for t in set(tokens))
        n = len(self.docs)
        self.idf = {t: math.log((n + 1) / (c + 1)) + 1.0 for t, c in df.items()}
        self.sparse_vectors = []
        for tokens in token_lists:
            counts, total = Counter(tokens), (len(tokens) or 1)
            vec = {t: (c / total) * self.idf[t] for t, c in counts.items()}
            norm = math.sqrt(sum(w * w for w in vec.values())) or 1.0
            self.sparse_vectors.append({t: w / norm for t, w in vec.items()})

    def _load_or_encode_dense(self, dense_model):
        doc_ids = [d["doc_id"] for d in self.docs]
        matrix_path = os.path.join(self.units_dir, UNIT_DENSE_MATRIX)
        meta_path = os.path.join(self.units_dir, UNIT_DENSE_META)
        if os.path.isfile(matrix_path) and os.path.isfile(meta_path):
            with open(meta_path, "r", encoding="utf-8") as f:
                meta = json.load(f)
            matrix = np.load(matrix_path)
            if (meta.get("doc_ids") == doc_ids and matrix.shape[0] == len(doc_ids)
                    and meta.get("units_jsonl_sha256") == self.units_sha256
                    and meta.get("search_windows_jsonl_sha256") == self.windows_sha256):
                return matrix.astype(np.float32), "precalculada"
            stale = "matriz en disco desactualizada; "
        else:
            stale = ""
        if dense_model is None:
            return None, stale + "sin_modelo_denso"
        matrix = dense_model.encode([d["embed_text"] for d in self.docs], batch_size=32, normalize_embeddings=True)
        return np.asarray(matrix, dtype=np.float32), stale + "calculada:" + str(getattr(dense_model, "backend", "torch"))

    def _sparse_ranking(self, query_tokens):
        counts = Counter(query_tokens)
        if not counts:
            return []
        q_vec = {t: (c / len(query_tokens)) * self.idf.get(t, 1.0) for t, c in counts.items()}
        q_norm = math.sqrt(sum(w * w for w in q_vec.values())) or 1.0
        scores = []
        for i, d_vec in enumerate(self.sparse_vectors):
            dot = sum(w * d_vec.get(t, 0.0) for t, w in q_vec.items()) / q_norm
            if dot > 0.02:
                scores.append((i, dot))
        scores.sort(key=lambda x: (-x[1], x[0]))
        return scores[:UNIT_TOP_DOCS]

    def _dense_ranking(self, query_embeddings):
        if self.dense_embeddings is None or not query_embeddings:
            return []
        sims = np.max(np.stack([self.dense_embeddings @ q for q in query_embeddings]), axis=0)
        order = np.argsort(-sims, kind="stable")[:UNIT_TOP_DOCS]
        return [(int(i), float(sims[i])) for i in order if sims[i] > 0.15]

    def rank_units(self, query_tokens, query_embeddings=()):
        """Unidades ordenadas por puntuacion: RRF de documentos (unidad o ventana), maximo por unidad, propagacion
        por remisiones de las unidades ganadoras e impulso por excepciones."""
        doc_scores = {}
        for weight, ranking in ((1.2, self._sparse_ranking(query_tokens)), (1.0, self._dense_ranking(query_embeddings))):
            for rank, (i, _score) in enumerate(ranking, 1):
                doc_scores[i] = doc_scores.get(i, 0.0) + weight / (UNIT_K_RRF + rank)
        best = {}
        for i, score in doc_scores.items():
            uid = self.docs[i]["unit_id"]
            if score > best.get(uid, (0.0, None))[0]:
                best[uid] = (score, i)
        base = {uid: score for uid, (score, _i) in best.items()}
        scores = dict(base)
        reasons = {uid: ["BUSQUEDA"] for uid in base}
        winners = sorted(base, key=lambda u: (-base[u], u))[:UNIT_TOP_UNITS]
        for src in winners:
            targets = {t for ref in self.units[src].get("cross_refs") or [] for t in ref.get("target_unit_ids") or []}
            for tgt in sorted(targets):
                if tgt == src or tgt not in self.units:
                    continue
                scores[tgt] = scores.get(tgt, 0.0) + UNIT_REF_PROPAGATION * base[src]
                reasons.setdefault(tgt, []).append("REMISION_DESDE:" + src)
        for uid in scores:
            if self.units[uid].get("exception_markers"):
                scores[uid] *= UNIT_EXCEPTION_BONUS
                reasons[uid].append("EXCEPCION")
        ranked = []
        for uid, score in sorted(scores.items(), key=lambda x: (-x[1], x[0])):
            doc = self.docs[best[uid][1]] if uid in best else None
            ranked.append({"unit_id": uid, "score": score, "best_doc": doc["doc_id"] if doc else None,
                           "passage_ids": doc["passage_ids"] if doc else list(self.units[uid]["original_passage_ids"]),
                           "reasons": reasons[uid]})
        return ranked

    @staticmethod
    def passage_scores(ranked_units, top_units: int = UNIT_TOP_UNITS) -> Dict[str, float]:
        """Puntuacion RRF de las unidades ganadoras agregada a sus pasajes (si gano una ventana, los de la ventana)."""
        out = {}
        for rank, item in enumerate(ranked_units[:top_units], 1):
            for pid in item["passage_ids"]:
                out[pid] = max(out.get(pid, 0.0), 1.0 / (UNIT_K_RRF + rank))
        return out


# ---------------------------------------------------------------------------------------------------------------
# M2 - recuperacion por subconsultas de la descomposicion previa (ADA_QUERY_DECOMPOSITION=1): presupuesto
# proporcional, busqueda paralela controlada y deduplicacion en cascada. Solo estructura: sin articulos ni paginas.
# ---------------------------------------------------------------------------------------------------------------
PC_CHANNEL_WEIGHT = 0.15        # M9b: peso del canal Padre-Hijo en la fusion RRF (calibrado: R@5 DEV 0.758 -> 0.790)
PC_WIDE_MIN_SUBQUERIES = 5      # M9b: desde aqui la consulta multievento es "amplia"
PC_WIDE_REF_DEPTH = 2           # M9b: saltos de remision en consultas amplias
PC_EXPANSION_PER_PASSAGE = 2    # M9b: pasajes remitidos que se anexan por pasaje seleccionado
PC_AUX_TOP_MULTI = 3            # M9b: contextos de nivel 2-3 en una consulta multievento
PC_AUX_TOP_WIDE = 5             # M9b: contextos de nivel 2-3 en una consulta amplia
MULTI_EVENT_B_MAX = 10          # pasajes que se reparten entre las subconsultas
MULTI_EVENT_K_MIN = 2           # minimo por subconsulta
MULTI_EVENT_HARD_CAP = 12       # tope duro de pasajes entregados al generador y al verificador
MULTI_EVENT_MAX_WORKERS = 3     # hilos de recuperacion (limite de RAM de produccion)
DEDUP_SIMILARITY = 0.85         # similitud textual a partir de la cual dos pasajes son el mismo
CORRELATION_MIN = 0.5           # parecido minimo entre el apartado que remite y su apartado paralelo
CORRELATION_MIN_TOKENS = 8      # frases mas cortas (encabezados, numeraciones) no cuentan para la correlacion
_CORR_SENT_SPLIT = re.compile(r"(?<=[.;])\s+")
_DEDUP_TOKEN_RE = re.compile(r"\w+", re.UNICODE)


def multi_event_budget(n_subqueries, b_max=MULTI_EVENT_B_MAX, k_min=MULTI_EVENT_K_MIN, hard_cap=MULTI_EVENT_HARD_CAP):
    """(pasajes por subconsulta, total) para n subconsultas: k = max(K_MIN, ceil(B_MAX / n)) y
    total = min(HARD_CAP, max(B_MAX, n * K_MIN)). Con n <= 0 se trata como una sola subconsulta."""
    n = max(1, int(n_subqueries or 1))
    per_sub = max(int(k_min), int(math.ceil(float(b_max) / n)))
    total = min(int(hard_cap), max(int(b_max), n * int(k_min)))
    return per_sub, total


def parent_child_weight():
    """Peso del canal Padre-Hijo en la fusion: RRE_PARENT_CHILD_WEIGHT (0..2; PC_CHANNEL_WEIGHT por defecto)."""
    try:
        return min(2.0, max(0.0, float(os.environ.get("RRE_PARENT_CHILD_WEIGHT", "") or PC_CHANNEL_WEIGHT)))
    except ValueError:
        return PC_CHANNEL_WEIGHT


FAMILY_LOOKAHEAD = 3            # M17: candidatos de cada subconsulta que se miran para cubrir una familia nueva
_FAMILY_PREFIX = re.compile(r"^(?:art(?:icle|[ií]culo)?\.?|section|secci[oó]n|appendix|ap[eé]ndice)\s*", re.IGNORECASE)
_FAMILY_ROOT = re.compile(r"[A-Za-z]?\d+")


def family_diversity_enabled():
    """M17: RRE_FAMILY_DIVERSITY (1 por defecto; 0 restaura el reparto por turnos estricto)."""
    return os.environ.get("RRE_FAMILY_DIVERSITY", "1").strip() != "0"


def article_family(item):
    """M17: familia normativa de un pasaje = raiz de su article_id ('Article 18.2.2' -> '18', '7.1' -> '7',
    'F1.3.6' -> 'f1'). None si el pasaje no tiene article_id reconocible."""
    aid = _FAMILY_PREFIX.sub("", str((item or {}).get("article_id") or "").strip())
    m = _FAMILY_ROOT.match(aid)
    return m.group(0).lower() if m else None


def multi_event_workers():
    """Hilos de recuperacion por subconsulta: RRE_MULTI_EVENT_WORKERS (1..3; 3 por defecto)."""
    raw = os.environ.get("RRE_MULTI_EVENT_WORKERS", "").strip()
    try:
        val = int(raw) if raw else MULTI_EVENT_MAX_WORKERS
    except ValueError:
        val = MULTI_EVENT_MAX_WORKERS
    return min(MULTI_EVENT_MAX_WORKERS, max(1, val))


def _dedup_tokens(item):
    return set(_DEDUP_TOKEN_RE.findall(str((item or {}).get("text_original") or "").lower()))


def text_similarity(tokens_a, tokens_b):
    """Solapamiento de vocabulario respecto al pasaje mayor: 1.0 = mismo texto; >= 0.85 = duplicado."""
    if not tokens_a or not tokens_b:
        return 0.0
    return len(tokens_a & tokens_b) / float(max(len(tokens_a), len(tokens_b)))


def _article_page_key(item):
    art = re.sub(r"\s+", " ", str((item or {}).get("article_id") or "").lower().strip())
    art = re.sub(r"^article\s+", "", art).strip()
    page = (item or {}).get("page")
    if not art or page is None:
        return None
    return art, str(page)


class _CascadeDeduplicator:
    """Seleccion sin duplicados en cascada: 1) mismo passage_id, 2) similitud textual >= DEDUP_SIMILARITY,
    3) mismo par (articulo, pagina). duplicate_of(item) -> (pasaje seleccionado equivalente, regla) o (None, None)."""

    def __init__(self, threshold=DEDUP_SIMILARITY):
        self.threshold = threshold
        self.order: List[str] = []
        self._tokens: Dict[str, set] = {}
        self._art_page: Dict[Any, str] = {}

    def duplicate_of(self, item):
        pid = (item or {}).get("passage_id")
        if pid in self._tokens:
            return pid, "id"
        toks = _dedup_tokens(item)
        for sel in self.order:
            if text_similarity(toks, self._tokens[sel]) >= self.threshold:
                return sel, "similitud"
        key = _article_page_key(item)
        if key is not None and key in self._art_page:
            return self._art_page[key], "articulo_pagina"
        return None, None

    def add(self, item):
        pid = item["passage_id"]
        self.order.append(pid)
        self._tokens[pid] = _dedup_tokens(item)
        key = _article_page_key(item)
        if key is not None and key not in self._art_page:
            self._art_page[key] = pid


class ReasoningRetrievalEngine:
    """
    RRE: High-precision hybrid neural-lexical retriever with graph expansion
    designed for arbitration and regulatory rules.
    """

    def __init__(self, base_dir="data/processed/rebuild_2026_08_corrected", allow_degraded: bool | None = None, enable_code_matching: bool = True, enable_chunk_stitching: bool | None = None, max_expansion_pages: int = 3, enable_semantic_ranker: bool = False, enable_referee_disambiguation: bool = False, enable_ood_detector: bool = False, enable_negative_domain_anchors: bool = False, shadow_mode_negative_anchors: bool = False, enable_shadow_mode_multisource: bool = False, shadow_log_path: str = "scratch/shadow_multisource_evaluation.jsonl", enable_scope_preference: bool | None = None, data_context: Optional[DataContext] = None):
        self.base_dir = base_dir
        self.data_context = data_context
        if allow_degraded is None:
            allow_degraded = os.environ.get("RRE_ALLOW_DEGRADED_LEXICAL", "").strip().lower() in {"1", "true", "yes", "on"}
        self.allow_degraded = bool(allow_degraded)
        self.enable_code_matching = enable_code_matching        # Feature flag: Chunk Stitching (activado por defecto en arquitectura Lean, desactivable explícitamente)
        if enable_chunk_stitching is None:
            env_val = os.environ.get("RRE_ENABLE_CHUNK_STITCHING", "").strip().lower()
            if env_val in {"0", "false", "no", "off"}:
                enable_chunk_stitching = False
            else:
                enable_chunk_stitching = True
        self.enable_chunk_stitching = bool(enable_chunk_stitching)
        self.max_expansion_pages = max_expansion_pages

        # Feature flags Fase 3: RRE 3.0 (desactivados por defecto)
        if not enable_semantic_ranker:
            enable_semantic_ranker = os.environ.get("RRE_ENABLE_SEMANTIC_RANKER", "").strip().lower() in {"1", "true", "yes", "on"}
        self.enable_semantic_ranker = bool(enable_semantic_ranker)

        if not enable_referee_disambiguation:
            enable_referee_disambiguation = os.environ.get("RRE_ENABLE_REFEREE_DISAMBIGUATION", "").strip().lower() in {"1", "true", "yes", "on"}
        self.enable_referee_disambiguation = bool(enable_referee_disambiguation)

        if not enable_ood_detector:
            enable_ood_detector = os.environ.get("RRE_ENABLE_OOD_DETECTOR", "").strip().lower() in {"1", "true", "yes", "on"}
        self.enable_ood_detector = bool(enable_ood_detector)

        # Feature flags Fase 4.2.1: BK-01 Negative Domain Anchors (desactivados por defecto)
        if not enable_negative_domain_anchors:
            enable_negative_domain_anchors = os.environ.get("RRE_ENABLE_NEGATIVE_DOMAIN_ANCHORS", "").strip().lower() in {"1", "true", "yes", "on"}
        self.enable_negative_domain_anchors = bool(enable_negative_domain_anchors)

        if not shadow_mode_negative_anchors:
            shadow_mode_negative_anchors = os.environ.get("RRE_SHADOW_MODE_NEGATIVE_ANCHORS", "").strip().lower() in {"1", "true", "yes", "on"}
        self.shadow_mode_negative_anchors = bool(shadow_mode_negative_anchors)

        # Feature flag Fase 4.2.3: Multisource Sidecar Shadow Mode (desactivado por defecto)
        if not enable_shadow_mode_multisource:
            enable_shadow_mode_multisource = os.environ.get("RRE_ENABLE_SHADOW_MODE_MULTISOURCE", "").strip().lower() in {"1", "true", "yes", "on"}
        self.enable_shadow_mode_multisource = bool(enable_shadow_mode_multisource)
        self.shadow_log_path = shadow_log_path
        self.sidecar_retriever = None
        self.last_shadow_result = None

        self.passages_file = os.path.join(base_dir, "passages_candidate.json")
        self.graph_file = os.path.join(base_dir, "knowledge_graph_candidate.json")
        self.sparse_index_file = os.path.join(base_dir, "vector_index_candidate.json")
        self.dense_embeddings_file = os.path.join(base_dir, "dense_embeddings_candidate.npy")
        self.dense_meta_file = os.path.join(base_dir, "dense_embeddings_meta.json")

        self.passages = []
        self.passages_by_id = {}
        self.graph_edges = []
        self.graph_adj = {}  # pid -> list of target pids
        self.sparse_index = {}
        self.dense_embeddings = None
        self.dense_meta = {}
        self.dense_model = None
        self.operating_mode = "UNINITIALIZED"
        self.degradation_reason = None
        self.source_sha256_verified = False

        self._load_resources()
        self._validate_dense_matrix_and_meta()
        self._init_dense_model()
        self._determine_operating_mode()

        # Inicializar componentes Fase 3 si están habilitados
        self.stitcher = PassageStitcher(self.passages_by_id, max_expansion_pages=self.max_expansion_pages) if self.enable_chunk_stitching else None
        self.ood_detector = OODDetector(self.dense_model, self.dense_embeddings) if self.enable_ood_detector else None

        # Mision 8C: canal de unidades article_units_v2 (RRE_UNIT_RETRIEVAL=1; desactivado por defecto)
        self.last_unit_retrieval = None
        self.unit_index = None
        if unit_retrieval_enabled():
            units_dir = os.environ.get("RRE_UNITS_DIR", "").strip() or UNIT_RETRIEVAL_DIR
            self.unit_index = UnitRetrievalIndex(units_dir, self.passages_by_id,
                                                 self.dense_model if self.operating_mode == "HYBRID" else None)

        # M9b: canal Padre-Hijo (data/derived/parent_child_v1; RRE_PARENT_CHILD=1 por defecto). Si la capa no esta
        # disponible o no es coherente, el motor sigue sin el canal (se informa en parent_child_note).
        self.parent_child = None
        self.parent_child_note = "desactivado"
        if parent_child_enabled():
            try:
                self.parent_child = build_channel(self.passages_by_id)
                self.parent_child_note = "activo:" + self.parent_child.index.dense_source
            except (OSError, ValueError, KeyError) as exc:
                self.parent_child_note = ("no_disponible: " + str(exc))[:200]
                print(f"[LOG] [RRE] Canal Padre-Hijo no disponible: {exc}")

        # Fase 11 - R3: preferencia por ambito (desactivada por defecto; RRE_ENABLE_SCOPE_PREFERENCE=1)
        from src.scope_preference import ScopePreference, flag_enabled
        self.enable_scope_preference = flag_enabled(enable_scope_preference)
        self.scope_preference = ScopePreference() if self.enable_scope_preference else None

        # Inicializar componente Sidecar Shadow Mode si está habilitado
        if self.enable_shadow_mode_multisource:
            self._init_sidecar_retriever()

        if not self.allow_degraded and self.operating_mode != "HYBRID":
            raise RuntimeError(
                f"Inicialización de RRE rechazada: Se requiere modo HYBRID pero el motor operaría en modo "
                f"'{self.operating_mode}' debido a: {self.degradation_reason}"
            )

    def _init_sidecar_retriever(self):
        """Inicializa el recuperador Sidecar con aislamiento total de errores."""
        try:
            from src.multisource_retriever import MultisourceRetriever
            self.sidecar_retriever = MultisourceRetriever()
        except Exception as e:
            # En caso de fallo de inicialización, no bloquear RRE
            self.sidecar_retriever = None


    def _is_supplementary_enabled(self) -> bool:
        """Verifica si la recuperación suplementaria está explícitamente activada por el flag canónico."""
        env_val = os.environ.get("RRE_ENABLE_SHADOW_MODE_MULTISOURCE")
        if env_val is not None:
            return env_val.strip().lower() in {"1", "true", "yes", "on"}
        return bool(getattr(self, "enable_shadow_mode_multisource", False))

    def retrieve_supplementary(self, query: str, top_k: int = 3, min_score: float = 2.0) -> list:
        """Safely retrieves supplementary passages from multisource sidecar only when explicitly enabled."""
        if not self._is_supplementary_enabled():
            return []
        try:
            if self.sidecar_retriever is None:
                from src.multisource_retriever import MultisourceRetriever
                self.sidecar_retriever = MultisourceRetriever()
            if hasattr(self.sidecar_retriever, "retrieve_supplementary"):
                matches = self.sidecar_retriever.retrieve_supplementary(query, top_k=top_k, min_score=min_score)
            else:
                fetch_k = max(top_k + len(DEACTIVATED_SUPPLEMENTARY_CHUNK_IDS), top_k)
                res = self.sidecar_retriever.search(query, top_k=fetch_k, min_score=min_score)
                matches = res.get("matches", []) if res.get("status") == "SUCCESS" else []
            filtered = [
                m for m in matches
                if m.get("chunk_id") not in DEACTIVATED_SUPPLEMENTARY_CHUNK_IDS
                and (m.get("source_kun_id") or (m.get("metadata") or {}).get("source_kun_id")) not in DEACTIVATED_SUPPLEMENTARY_KUN_IDS
            ]
            return filtered[:top_k]
        except Exception:
            pass
        return []

    def _execute_shadow_sidecar_retrieval(self, query: str, primary_evidence: List[Dict[str, Any]]) -> Dict[str, Any]:
        """
        Ejecuta la recuperación Sidecar en modo sombra.
        - Completamente aislado de la respuesta principal.
        - No modifica `primary_evidence`.
        - Registra el log de evaluación comparativa.
        """
        import time
        t0 = time.perf_counter()
        shadow_record = {
            "timestamp": time.time(),
            "query": query,
            "primary_top1_id": primary_evidence[0].get("passage_id") if primary_evidence else None,
            "primary_top1_article": primary_evidence[0].get("article_id") if primary_evidence else None,
            "primary_top1_score": primary_evidence[0].get("score") if primary_evidence else None,
            "sidecar_status": "DISABLED",
            "sidecar_matches": [],
            "sidecar_elapsed_ms": 0.0,
            "shadow_overhead_ms": 0.0
        }

        if not self.enable_shadow_mode_multisource:
            return shadow_record

        if self.sidecar_retriever is None:
            self._init_sidecar_retriever()

        if self.sidecar_retriever is None:
            shadow_record["sidecar_status"] = "INITIALIZATION_FAILED"
            self.last_shadow_result = shadow_record
            self._write_shadow_log(shadow_record)
            return shadow_record

        try:
            # Ejecutar búsqueda con timeout de seguridad (100ms)
            sidecar_res = self.sidecar_retriever.search(query, top_k=3, min_score=0.05, timeout_ms=100.0)
            shadow_record["sidecar_status"] = sidecar_res.get("status", "UNKNOWN")
            shadow_record["sidecar_elapsed_ms"] = sidecar_res.get("elapsed_ms", 0.0)
            shadow_record["sidecar_matches"] = sidecar_res.get("matches", [])
        except Exception as e:
            shadow_record["sidecar_status"] = f"ERROR: {type(e).__name__}: {str(e)}"

        overhead_ms = (time.perf_counter() - t0) * 1000.0
        shadow_record["shadow_overhead_ms"] = round(overhead_ms, 3)
        self.last_shadow_result = shadow_record
        self._write_shadow_log(shadow_record)
        return shadow_record

    def _write_shadow_log(self, record: Dict[str, Any]):
        """Escribe el registro de evaluación en el archivo de log con manejo seguro de concurrencia/fallos."""
        try:
            if not self.shadow_log_path:
                return
            log_dir = os.path.dirname(self.shadow_log_path)
            if log_dir and not os.path.exists(log_dir):
                os.makedirs(log_dir, exist_ok=True)
            with open(self.shadow_log_path, "a", encoding="utf-8") as f:
                f.write(json.dumps(record, ensure_ascii=False) + "\n")
        except Exception:
            # Jamás interrumpir el flujo del RRE por un fallo de escritura de log
            pass

    def _load_resources(self):
        if not os.path.exists(self.passages_file):
            raise FileNotFoundError(f"RRE passages file not found: {self.passages_file}")

        # Pasajes y aristas compartidos con los demas motores (solo lectura)
        self.data_context = DataContext.resolve(self.passages_file, self.graph_file, self.data_context)
        self.passages = self.data_context.passages
        self.passages_by_id = self.data_context.passages_by_id
        self.graph_edges = self.data_context.graph_edges
        for edge in self.graph_edges:
            src = edge.get("source")
            tgt = edge.get("target")
            if src and tgt:
                self.graph_adj.setdefault(src, []).append({
                    "target": tgt,
                    "relation": edge.get("relation_type", "references_article")
                })

        if os.path.exists(self.sparse_index_file):
            with open(self.sparse_index_file, "r", encoding="utf-8") as f:
                self.sparse_index = json.load(f)

        self.clause_index = self._build_clause_index()

        if os.path.exists(self.dense_embeddings_file):
            try:
                self.dense_embeddings = np.load(self.dense_embeddings_file)
            except Exception as e:
                raise ValueError(f"Error crítico al leer la matriz densa {self.dense_embeddings_file}: {e}")

        if os.path.exists(self.dense_meta_file):
            with open(self.dense_meta_file, "r", encoding="utf-8") as f:
                self.dense_meta = json.load(f)

    def _validate_dense_matrix_and_meta(self):
        """
        Validación exhaustiva de integridad matemática y referencial de la matriz densa.
        Si la matriz o sus metadatos están presentes pero presentan cualquier corrupción o desalineación,
        se lanza un ValueError explícito y accionable.
        """
        if self.dense_embeddings is None and not self.dense_meta:
            # Matriz no provista en absoluto (degradación léxica permitida únicamente si se solicita explícitamente)
            return

        if self.dense_embeddings is None and self.dense_meta:
            raise ValueError(
                f"Inconsistencia crítica en RRE: Existen metadatos ({self.dense_meta_file}) "
                f"pero no se encontró el archivo de matriz densa ({self.dense_embeddings_file})."
            )

        if self.dense_embeddings is not None and not self.dense_meta:
            raise ValueError(
                f"Inconsistencia crítica en RRE: La matriz densa existe ({self.dense_embeddings_file}) "
                f"pero faltan sus metadatos de procedencia ({self.dense_meta_file})."
            )

        # 1. Validación de forma y número de pasajes
        expected_rows = len(self.passages)
        expected_dim = 384
        if not isinstance(self.dense_embeddings, np.ndarray):
            raise TypeError("La matriz densa debe ser una instancia válida de numpy.ndarray.")

        if len(self.dense_embeddings.shape) != 2:
            raise ValueError(
                f"Forma inválida en matriz densa: Se esperaban 2 dimensiones, se obtuvieron {self.dense_embeddings.ndim}."
            )

        n_rows, n_cols = self.dense_embeddings.shape
        if n_rows != expected_rows:
            raise ValueError(
                f"Discrepancia en número de pasajes: El corpus contiene {expected_rows} pasajes "
                f"pero la matriz densa contiene {n_rows} filas."
            )

        if n_cols != expected_dim:
            raise ValueError(
                f"Discrepancia dimensional: Dimensión del modelo esperada {expected_dim}, "
                f"pero la matriz densa tiene dimensión {n_cols}."
            )

        # 2. Valores finitos (sin NaNs ni Infs)
        if not np.all(np.isfinite(self.dense_embeddings)):
            nan_count = int(np.sum(np.isnan(self.dense_embeddings)))
            inf_count = int(np.sum(np.isinf(self.dense_embeddings)))
            raise ValueError(
                f"Matriz densa corrupta: Contiene valores no finitos ({nan_count} NaNs, {inf_count} Infs)."
            )

        # 3. Coherencia de Metadatos
        meta_num = self.dense_meta.get("num_passages")
        if meta_num != expected_rows:
            raise ValueError(
                f"Metadatos inconsistentes: 'num_passages'={meta_num} != pasajes del corpus={expected_rows}."
            )

        meta_dim = self.dense_meta.get("dimension")
        if meta_dim != expected_dim:
            raise ValueError(
                f"Metadatos inconsistentes: 'dimension'={meta_dim} != dimensión esperada={expected_dim}."
            )

        meta_model = self.dense_meta.get("model_name")
        if meta_model != "sentence-transformers/all-MiniLM-L6-v2":
            raise ValueError(
                f"Metadatos incompatibles: Modelo de origen declarado '{meta_model}', se requiere 'sentence-transformers/all-MiniLM-L6-v2'."
            )

        # 4. Verificación exhaustiva 1:1 de passage_ids (longitud, duplicados y orden)
        meta_ids = self.dense_meta.get("passage_ids", [])
        if len(meta_ids) != expected_rows:
            raise ValueError(
                f"Longitud de passage_ids en metadatos ({len(meta_ids)}) difiere del corpus ({expected_rows})."
            )

        if len(set(meta_ids)) != len(meta_ids):
            duplicates = [item for item, count in Counter(meta_ids).items() if count > 1]
            raise ValueError(f"Identificadores duplicados en passage_ids de metadatos: {duplicates[:5]}.")

        corpus_ids = [p["passage_id"] for p in self.passages]
        if meta_ids != corpus_ids:
            # Buscar el primer índice discordante para mensaje de error preciso
            for i, (m_id, c_id) in enumerate(zip(meta_ids, corpus_ids)):
                if m_id != c_id:
                    raise ValueError(
                        f"Desalineación en orden de pasajes en índice {i}: "
                        f"Metadatos='{m_id}' vs Corpus='{c_id}'."
                    )
            raise ValueError("La lista de passage_ids de metadatos no coincide exactamente con el orden del corpus.")

        # 5. Integridad del hash del corpus declarado frente a fuente de verdad
        expected_sha = "9426b10d11c21a4cb9eb23150c2c4fc95bfcd463511e66ba451d2cff005ae620"
        meta_sha = str(self.dense_meta.get("source_sha256", "")).lower()
        if meta_sha != expected_sha:
            raise ValueError(
                f"Discrepancia criptográfica en metadatos: source_sha256 declarado '{meta_sha}' "
                f"no coincide con la edición oficial SOR 2026-08 '{expected_sha}'."
            )

        # Comprobar si el PDF físico existe en disco para verificación efectiva
        pdf_candidate = os.path.join(os.path.dirname(os.path.dirname(self.base_dir)), "raw", "sor_2026_08_rebuild", "IJF_Sport_and_Organisation_Rules_2026_08_14.pdf")
        if os.path.exists(pdf_candidate):
            import hashlib
            h = hashlib.sha256()
            with open(pdf_candidate, "rb") as f:
                while chunk := f.read(65536):
                    h.update(chunk)
            real_sha = h.hexdigest().lower()
            if real_sha == expected_sha:
                self.source_sha256_verified = True
            else:
                raise ValueError(
                    f"Fallo de verificación criptográfica del PDF físico: SHA-256 calculado '{real_sha}' "
                    f"no coincide con el esperado '{expected_sha}'."
                )

    def _init_dense_model(self):
        """Load only an explicitly prepared local snapshot; never download during app startup."""
        configured_path = os.environ.get("RRE_MODEL_PATH", "").strip()
        candidates = []
        if configured_path:
            candidates.append(os.path.abspath(os.path.expanduser(configured_path)))

        cache_pattern = os.path.expanduser(
            "~/.cache/huggingface/hub/models--sentence-transformers--all-MiniLM-L6-v2/snapshots/*"
        )
        candidates.extend(sorted(glob.glob(cache_pattern), reverse=True))

        # Backend: RRE_DENSE_BACKEND=auto (por defecto: ONNX si el snapshot trae model.onnx; si no, PyTorch),
        # onnx (preferir ONNX; si falta el archivo o onnxruntime, PyTorch) o torch (solo PyTorch).
        backend = os.environ.get("RRE_DENSE_BACKEND", "auto").strip().lower() or "auto"
        if backend not in {"auto", "onnx", "torch"}:
            raise ValueError(f"RRE_DENSE_BACKEND no valido: '{backend}' (use auto, onnx o torch)")
        self.dense_backend = None
        self.dense_backend_note = None
        if backend != "torch":
            if self._init_onnx_dense_model(candidates):
                return
            if backend == "onnx":
                print(f"[LOG] [RRE] RRE_DENSE_BACKEND=onnx no disponible ({self.dense_backend_note}); se usa PyTorch.")

        try:
            from sentence_transformers import SentenceTransformer
        except Exception as e:
            self.dense_model = None
            self.degradation_reason = f"No se pudo importar SentenceTransformer: {e}"
            return

        errors = []
        seen = set()
        for candidate in candidates:
            if candidate in seen or not os.path.isdir(candidate):
                continue
            seen.add(candidate)
            try:
                model = SentenceTransformer(candidate, local_files_only=True)
                dimension = model.get_sentence_embedding_dimension()
                if dimension != 384:
                    raise ValueError(
                        f"El modelo local devuelve dimensión {dimension}; se requieren 384."
                    )
                self.dense_model = model
                self.dense_backend = "torch"
                self.degradation_reason = None
                return
            except Exception as e:
                errors.append(f"{candidate}: {e}")

        self.dense_model = None
        self.degradation_reason = (
            "No se encontró un snapshot local verificado de "
            "sentence-transformers/all-MiniLM-L6-v2. Ejecute primero "
            "'python scripts/setup_model.py'."
        )
        if errors:
            self.degradation_reason += " Errores de carga local: " + " | ".join(errors[:2])

    def _init_onnx_dense_model(self, candidates):
        """Carga el embedder ONNX del primer snapshot local que traiga model.onnx. Sin PyTorch y sin descargas."""
        dirs = list(dict.fromkeys(c for c in candidates if os.path.isdir(c)))
        try:
            from src.onnx_embedder import OnnxEmbedder, find_onnx_model
        except Exception as e:
            self.dense_backend_note = f"onnxruntime/tokenizers no disponibles: {e}"
            return False
        errors = []
        for candidate in dirs:
            if not find_onnx_model(candidate):
                continue
            try:
                model = OnnxEmbedder(candidate)
                dimension = model.get_sentence_embedding_dimension()
                if dimension != 384:
                    raise ValueError(f"El modelo ONNX devuelve dimensión {dimension}; se requieren 384.")
                self.dense_model = model
                self.dense_backend = "onnx"
                self.degradation_reason = None
                return True
            except Exception as e:
                errors.append(f"{candidate}: {e}")
        self.dense_backend_note = ("errores ONNX: " + " | ".join(errors[:2])) if errors else "ningún snapshot local trae model.onnx"
        return False

    def _determine_operating_mode(self):
        """Select HYBRID only when dense, sparse and graph resources are coherent."""
        expected_sha = "9426b10d11c21a4cb9eb23150c2c4fc95bfcd463511e66ba451d2cff005ae620"
        corpus_ids = set(self.passages_by_id)

        # The lexical channel must always be usable; without it, neither mode can retrieve.
        index = self.sparse_index
        idf = index.get("idf") if isinstance(index, dict) else None
        vectors = index.get("vectors") if isinstance(index, dict) else None
        if not isinstance(idf, dict) or not idf or not isinstance(vectors, dict) or not vectors:
            raise RuntimeError(
                f"Índice léxico TF-IDF ausente o inválido: {self.sparse_index_file}. "
                "Reconstruya el índice antes de iniciar RRE."
            )
        if index.get("num_docs") != len(self.passages):
            raise ValueError(
                f"Número de documentos del índice léxico ({index.get('num_docs')}) "
                f"no coincide con los pasajes ({len(self.passages)})."
            )
        if str(index.get("source_sha256", "")).lower() != expected_sha:
            raise ValueError("El índice léxico no declara el SHA-256 de la edición oficial SOR 2026-08.")
        if set(vectors) != corpus_ids:
            missing = sorted(corpus_ids - set(vectors))
            extra = sorted(set(vectors) - corpus_ids)
            raise ValueError(
                f"IDs del índice léxico incompatibles con el corpus. Faltantes: {missing[:3]}; "
                f"no reconocidos: {extra[:3]}."
            )
        for term, weight in idf.items():
            if not isinstance(term, str) or not isinstance(weight, (int, float)) or not math.isfinite(weight):
                raise ValueError("El índice léxico contiene pesos IDF no válidos.")
        for pid, vector in vectors.items():
            passage_text = self.passages_by_id.get(pid, {}).get("text_original", "").strip()
            if not isinstance(vector, dict) or (not vector and passage_text):
                raise ValueError(f"Vector léxico vacío o inválido para el pasaje {pid}.")
            if any(not isinstance(w, (int, float)) or not math.isfinite(w) for w in vector.values()):
                raise ValueError(f"El vector léxico del pasaje {pid} contiene pesos no válidos.")

        # A graph can be absent only in explicitly authorized lexical-degraded mode.
        graph_ok = bool(self.graph_edges)
        for edge in self.graph_edges:
            src = edge.get("source")
            tgt = edge.get("target")
            if src not in corpus_ids or tgt not in corpus_ids:
                raise ValueError(
                    f"El grafo normativo contiene una arista hacia/desde un pasaje inexistente: {src} -> {tgt}."
                )

        has_matrix = (
            isinstance(self.dense_embeddings, np.ndarray)
            and self.dense_embeddings.shape == (len(self.passages), 384)
        )
        has_model = self.dense_model is not None
        missing = []
        if not has_matrix:
            missing.append("matriz densa ausente")
        if not has_model:
            missing.append(self.degradation_reason or "modelo neuronal no disponible")
        if not graph_ok:
            missing.append("grafo normativo ausente o sin aristas válidas")

        if not missing:
            self.operating_mode = "HYBRID"
            self.degradation_reason = None
        else:
            self.operating_mode = "DEGRADED_LEXICAL"
            self.degradation_reason = "; ".join(missing)

    # Mapeo bilingüe de términos técnicos y normativos del judo
    SPANISH_TO_ENGLISH_SYNONYMS = SPANISH_TO_ENGLISH_SYNONYMS

    def _tokenize(self, text):
        clean = text.lower().replace("á", "a").replace("é", "e").replace("í", "i").replace("ó", "o").replace("ú", "u").replace("ñ", "n")
        clean = apply_term_glossary(clean)   # M18: terminos de varias palabras («cabezas de serie» -> seeding)
        raw_tokens = re.findall(r"\b[a-zA-Z0-9_\-]{2,}\b", clean)
        tokens = []
        for t in raw_tokens:
            if t not in STOPWORDS:
                tokens.append(t)
                if "-" in t:
                    parts = [p for p in t.split("-") if len(p) >= 2 and p not in STOPWORDS]
                    tokens.extend(parts)
                if t in self.SPANISH_TO_ENGLISH_SYNONYMS:
                    syn = self.SPANISH_TO_ENGLISH_SYNONYMS[t]
                    tokens.extend(syn.split())

        # Normative Ontology Expansion (Phase 1 RRE 3.0)
        expanded_tokens, detected_domains = NormativeOntology.expand_token_stream(tokens)
        
        # Dampen procedural generic words if specific normative domains are detected
        if detected_domains and not any(d in detected_domains for d in [NormativeDomain.DRAW_AND_CONTEST_SYSTEM]):
            # If the query is about specific actions, penalties, ethics, head, etc.,
            # dampen procedural generic tokens (competitor, athlete, team) so table templates don't dominate BM25
            filtered_tokens = []
            for t in expanded_tokens:
                if t in NormativeOntology.PROCEDURAL_DAMPEN_WORDS and t in {"competitor", "competitors", "athlete", "athletes", "team", "teams"}:
                    continue
                filtered_tokens.append(t)
            if filtered_tokens:
                expanded_tokens = filtered_tokens

        return expanded_tokens

    def _sparse_search(self, query, top_k=20):
        tokens = self._tokenize(query)
        if not tokens or not self.sparse_index:
            return []

        counts = Counter(tokens)
        idf = self.sparse_index.get("idf", {})
        q_vec = {}
        q_norm_sq = 0.0
        for t, c in counts.items():
            w = (c / len(tokens)) * idf.get(t, 1.0)
            q_vec[t] = w
            q_norm_sq += w * w
        q_norm = math.sqrt(q_norm_sq) or 1.0
        q_vec = {t: w / q_norm for t, w in q_vec.items()}

        scores = []
        for pid, d_vec in self.sparse_index.get("vectors", {}).items():
            dot = sum(q_vec[t] * d_vec.get(t, 0.0) for t in q_vec)
            if dot > 0.02:
                scores.append((pid, dot))

        scores.sort(key=lambda x: x[1], reverse=True)
        return scores[:top_k]

    @staticmethod
    def _split_passage_clauses(text: str) -> List[str]:
        """Divide un pasaje largo en sus apartados numerados, literales o bloques normativos naturales."""
        cleaned = _PDF_HEADER_ELEMENT_RE.sub("", text or "")
        # Unir saltos de linea de flujo continuo preservando inicios de item numerado/literal o parrafo
        raw_blocks = re.split(r"(?=(?:^|\n)\s*(?:\d{1,2}\.\s+[A-Z]|[a-z]\)\s+|•\s+))", cleaned)
        clauses: List[str] = []
        for blk in raw_blocks:
            compact = re.sub(r"\s+", " ", blk).strip()
            if len(compact) < 35:
                continue
            if len(compact) <= 420:
                clauses.append(compact)
            else:
                # Dividir bloques extensos (p. ej. Art. 18.1 multi-regla) por oraciones para evitar dilucion TF-IDF
                sentences = re.split(r"(?<=[.!?])\s+(?=[A-Z\"“(\[])", compact)
                buf = ""
                for sent in sentences:
                    sent = sent.strip()
                    if not sent:
                        continue
                    if not buf:
                        buf = sent
                    elif len(buf) + 1 + len(sent) <= 360:
                        buf = f"{buf} {sent}"
                    else:
                        if len(buf) >= 35:
                            clauses.append(buf)
                        buf = sent
                if len(buf) >= 35:
                    clauses.append(buf)
        return clauses

    _CLAUSE_TOKEN_CANONICAL = CLAUSE_TOKEN_CANONICAL  # M14a: fuente unica en domain_lexicon

    @classmethod
    def _normalize_clause_token(cls, tok: str) -> str:
        return cls._CLAUSE_TOKEN_CANONICAL.get(tok, tok)

    def _build_clause_index(self):
        """Indice disperso en memoria por clausula/apartado (sin modificar el corpus oficial)."""
        if not self.sparse_index or not self.passages:
            return []
        idf = self.sparse_index.get("idf", {})
        entries = []
        for p in self.passages:
            pid = p["passage_id"]
            heading = " ".join(str(h) for h in p.get("heading_path", []))
            for clause in self._split_passage_clauses(p.get("text_original", "")):
                raw_toks = re.findall(r"\b[a-zA-Z0-9_\-]{2,}\b", f"{heading} {clause}".lower())
                toks = []
                for tok in raw_toks:
                    if tok not in STOPWORDS:
                        toks.append(self._normalize_clause_token(tok))
                        if "-" in tok:
                            toks.extend(
                                self._normalize_clause_token(part)
                                for part in tok.split("-")
                                if len(part) >= 2 and part not in STOPWORDS
                            )
                if len(toks) < 5:
                    continue
                counts = Counter(toks)
                total = len(toks)
                vec = {}
                norm_sq = 0.0
                for tok, cnt in counts.items():
                    w = (cnt / total) * idf.get(tok, 1.0)
                    vec[tok] = w
                    norm_sq += w * w
                norm = math.sqrt(norm_sq) or 1.0
                entries.append((pid, {t: w / norm for t, w in vec.items()}, set(counts.keys())))
        return entries

    def _clause_sparse_search(self, query: str, top_k: int = 25, exclude_history: bool = True):
        """Recupera pasajes cuyos apartados o viñetas individuales tienen alta concordancia lexica."""
        if not getattr(self, "clause_index", None) or not self.sparse_index:
            return []
        idf = self.sparse_index.get("idf", {})
        clean = query.lower().replace("á", "a").replace("é", "e").replace("í", "i").replace("ó", "o").replace("ú", "u").replace("ñ", "n")
        raw_direct = re.findall(r"\b[a-zA-Z0-9_\-]{2,}\b", clean)
        direct_tokens = []
        for t in raw_direct:
            if t not in STOPWORDS:
                norm_t = self._normalize_clause_token(t)
                direct_tokens.append(norm_t)
                if "-" in t:
                    direct_tokens.extend(
                        self._normalize_clause_token(p)
                        for p in t.split("-")
                        if len(p) >= 2 and p not in STOPWORDS
                    )
                if t in self.SPANISH_TO_ENGLISH_SYNONYMS:
                    direct_tokens.extend(
                        self._normalize_clause_token(s)
                        for s in self.SPANISH_TO_ENGLISH_SYNONYMS[t].split()
                    )

        # Palabras funcionales/interrogativas o de rol generico que diluyen subclausulas en preguntas situacionales
        generic_clause_words = {
            "rules", "rule", "system", "systems", "article", "judo", "athlete", "competitor",
            "contest", "otro", "otra", "being", "been", "his", "her", "their", "other",
            "should", "would", "could", "must", "can", "may", "what", "when", "where", "who",
            "how", "does", "do", "did", "done", "referee", "arbitro", "esta", "estan",
            "siendo", "debe", "deben", "hacer", "sobre", "hacia", "cual", "como", "cuando",
            "donde", "quien", "puede", "pueden", "waza",
        }
        # Deduplicar tokens sustantivos normalizados para que compuestos con guion o repeticiones
        # en la redaccion de la consulta no aplasten los terminos clave de la accion consultada.
        direct_set = {t for t in direct_tokens if not t.isdigit() and t not in generic_clause_words and t not in STOPWORDS}
        if not direct_set:
            return []

        q_vec = {}
        q_norm_sq = 0.0
        for t in direct_set:
            w = idf.get(t, 1.0)
            q_vec[t] = w
            q_norm_sq += w * w
        if not q_vec:
            return []
        q_norm = math.sqrt(q_norm_sq) or 1.0
        q_vec = {t: w / q_norm for t, w in q_vec.items()}

        min_overlap = 2 if len(direct_set) >= 2 else 1
        best_per_pid: Dict[str, float] = {}
        for pid, c_vec, c_tok_set in self.clause_index:
            if exclude_history and self._is_version_history_passage(pid):
                continue
            if len(direct_set & c_tok_set) < min_overlap:
                continue
            dot = sum(q_vec[t] * c_vec.get(t, 0.0) for t in q_vec)
            if dot >= 0.26 and dot > best_per_pid.get(pid, 0.0):
                best_per_pid[pid] = dot

        ranked = sorted(best_per_pid.items(), key=lambda x: x[1], reverse=True)
        return ranked[:top_k]

    def _dense_search(self, query, top_k=20):
        if self.dense_model is None or self.dense_embeddings is None:
            return []

        embeddings = self._query_embeddings(query)
        sims = np.dot(self.dense_embeddings, embeddings[0])
        for q_emb_proj in embeddings[1:]:
            sims = np.maximum(sims, np.dot(self.dense_embeddings, q_emb_proj))

        top_indices = np.argsort(sims)[::-1][:top_k]
        passage_ids = self.dense_meta.get("passage_ids", [p["passage_id"] for p in self.passages])
        results = []
        for idx in top_indices:
            score = float(sims[idx])
            if score > 0.15:
                results.append((passage_ids[idx], score))
        return results

    def _query_embeddings(self, query):
        """Vector de la consulta y, si difiere, el de su proyeccion al ingles con los terminos del lexicon."""
        if self.dense_model is None:
            return []
        embeddings = [self.dense_model.encode(query, normalize_embeddings=True)]

        # Cross-lingual dense projection for non-English queries containing mapped technical terms
        clean = query.lower().replace("á", "a").replace("é", "e").replace("í", "i").replace("ó", "o").replace("ú", "u").replace("ñ", "n")
        clean = apply_term_glossary(clean)   # M18
        raw_tokens = re.findall(r"\b[a-zA-Z0-9_\-]{2,}\b", clean)
        eng_parts = []
        for t in raw_tokens:
            if t not in STOPWORDS:
                if t in self.SPANISH_TO_ENGLISH_SYNONYMS:
                    eng_parts.append(self.SPANISH_TO_ENGLISH_SYNONYMS[t])
                else:
                    eng_parts.append(t)
        eng_query = " ".join(eng_parts)

        if eng_query and eng_query != query:
            embeddings.append(self.dense_model.encode(eng_query, normalize_embeddings=True))
        return embeddings

    def _parent_child_variants(self, query, domain_query, q_embeddings):
        """M10a: variantes de consulta del canal Padre-Hijo con su vector (las densas). La tecnica EN reutiliza el
        vector ya calculado; sin modelo denso las variantes quedan solo lexicas. La original ES entra en BM25 sin
        palabras funcionales (STOPWORDS bilingue del motor), que coinciden con las etiquetas ES de cualquier hijo."""
        variants = query_variants(query, domain_query)
        for v in variants:
            if v["name"] == "original_es":
                v["text"] = " ".join(t for t in pc_tokenize(v["text"]) if t not in STOPWORDS)
            if not v["dense"] or self.dense_model is None:
                continue
            if v["name"] == "technical_en" and q_embeddings:
                v["embedding"] = q_embeddings[0]
            else:
                v["embedding"] = self.dense_model.encode(v["text"], normalize_embeddings=True)
        return variants

    def _query_requests_document_history(self, query: str) -> bool:
        """Allow the version-history appendix only when the user explicitly asks about revisions."""
        normalized = (
            query.lower()
            .replace("á", "a").replace("é", "e").replace("í", "i")
            .replace("ó", "o").replace("ú", "u").replace("ñ", "n")
        )
        history_markers = (
            "version history", "document version history", "history of changes",
            "change log", "previous version", "version changes", "sor amendments",
            "regulation updates", "historial de versiones", "historial de cambios",
            "version anterior", "versiones anteriores", "cambios de version",
            "que cambio", "que cambios hubo", "actualizaciones del reglamento",
            "modificaciones del reglamento"
        )
        return any(marker in normalized for marker in history_markers)

    def _is_version_history_passage(self, passage_id: str) -> bool:
        """Identify passages indexed under document-control/version-history headings."""
        passage = self.passages_by_id.get(passage_id, {})
        headings = " ".join(str(item) for item in passage.get("heading_path", [])).lower()
        article_id = str(passage.get("article_id", "")).strip().lower()
        return (
            article_id == "h1.1"
            or "document version history" in headings
            or headings.strip() == "document control"
        )

    def _anchor_pids(self, anchor):
        """Pasajes del corpus que cumplen un ancla estructural (articulo + concepto); cacheado por ancla.
        Si varios pasajes tienen el mismo texto (solapamiento de segmentacion), cuenta solo el primero del corpus."""
        cache = self.__dict__.setdefault("_anchor_cache", {})
        if anchor not in cache:
            pids, texts = [], set()
            for p in self.passages:
                pid, text = p.get("passage_id"), (p.get("text_original") or "").strip()
                if pid in self.passages_by_id and text not in texts and _onto.matches_anchor(p, anchor):
                    pids.append(pid)
                    texts.add(text)
            cache[anchor] = pids
        return cache[anchor]

    def _article_passages(self, article_id):
        """Pasajes del corpus con ese article_id (cacheado)."""
        cache = self.__dict__.setdefault("_article_passages_cache", None)
        if cache is None:
            cache = {}
            for p in getattr(self, "passages", None) or []:
                cache.setdefault(str(p.get("article_id") or "").strip().lower(), []).append(p)
            self._article_passages_cache = cache
        return cache.get(str(article_id or "").strip().lower(), [])

    def _correlated_nodes(self, pid):
        """Nodos correlativos de un pasaje, solo por estructura (sin identificadores ni articulos fijos): por cada
        remision explicita del grafo (graph_adj), el apartado del pasaje que remite (la frase que menciona el articulo
        citado, sin la mencion, y la frase anterior) se compara frase a frase con los pasajes del articulo citado; se
        eligen los que tienen una frase paralela (text_similarity >= CORRELATION_MIN): la misma conducta con otra
        gradacion o condicion. Registros con formato de evidencia, del mas parecido al menos; cacheado por pasaje."""
        cache = self.__dict__.setdefault("_correlated_cache", {})
        if pid in cache:
            return cache[pid]
        by_id, adj = getattr(self, "passages_by_id", None) or {}, getattr(self, "graph_adj", None) or {}
        src = by_id.get(pid) or {}
        sents = [s for s in _CORR_SENT_SPLIT.split(" ".join(str(src.get("text_original") or "").split())) if s]
        scores: Dict[str, float] = {}
        for nb in adj.get(pid, []):
            art = str((by_id.get(nb.get("target")) or {}).get("article_id") or "").strip()
            if not art:
                continue
            mention = re.compile(rf"(?<![\w.]){re.escape(art)}(?!\w|\.\d)", re.IGNORECASE)
            ctx = []
            for i, s in enumerate(sents):
                if mention.search(s):
                    for c in (sents[i - 1] if i else "", mention.sub(" ", s)):
                        toks = set(_DEDUP_TOKEN_RE.findall(c.lower()))
                        if len(toks) >= CORRELATION_MIN_TOKENS:
                            ctx.append(toks)
            if not ctx:
                continue
            for p in self._article_passages(art):
                cpid = p.get("passage_id")
                if not cpid or cpid == pid:
                    continue
                best = 0.0
                for t in _CORR_SENT_SPLIT.split(" ".join(str(p.get("text_original") or "").split())):
                    tt = set(_DEDUP_TOKEN_RE.findall(t.lower()))
                    if len(tt) >= CORRELATION_MIN_TOKENS:
                        best = max([best] + [text_similarity(c, tt) for c in ctx])
                if best >= CORRELATION_MIN and best > scores.get(cpid, 0.0):
                    scores[cpid] = best
        out = []
        for cpid, sim in sorted(scores.items(), key=lambda x: x[1], reverse=True):
            p = by_id[cpid]
            url = f"{p.get('source_url', '')}#page={p.get('pdf_page_index')}"
            out.append({"passage_id": cpid, "article_id": p.get("article_id"), "page": p.get("pdf_page_index"),
                        "title": p.get("heading_path", [""])[0] if p.get("heading_path") else f"Articulo {p.get('article_id')}",
                        "score": 0.0, "source_url": url, "text_original": p.get("text_original", ""),
                        "is_seed": False, "is_stitched": False, "relation": "correlated_reference",
                        "correlation": round(sim, 3),
                        "source_spans": [{"kun": cpid, "page": p.get("pdf_page_index"), "url": url}]})
        cache[pid] = out
        return out

    def _boost_anchor(self, scores, anchor, bonus, inject=None):
        """Suma 'bonus' a los pasajes del ancla ya candidatos; con 'inject', incorpora tambien los que faltan."""
        for pid in self._anchor_pids(anchor):
            if pid in scores:
                scores[pid] += bonus
            elif inject is not None:
                scores[pid] = inject + bonus

    def retrieve(self, query: str, top_k: int = 5, min_confidence: float = 0.015, expand_graph: bool = True,
                 domain_query: Optional[str] = None, pc_ref_depth: Optional[int] = None,
                 pc_aux_top: Optional[int] = None):
        """
        Executes Reasoning Retrieval with Reciprocal Rank Fusion (RRF) and Graph Expansion.
        """
        # 1. Domain Validation & Tokenization
        tokens = self._tokenize(query)
        if not tokens:
            return {
                "status": "ABSTAIN",
                "reason": "EMPTY_OR_NON_SUBSTANTIVE_QUERY",
                "message": "La consulta no contiene términos normativos o técnicos válidos.",
                "evidence": [],
                "related_passages": [],
                "operating_mode": self.operating_mode,
                "degradation_reason": self.degradation_reason,
                "source_sha256_verified": self.source_sha256_verified
            }

        # 2. Dual-channel retrieval
        # No mezclar el apéndice de historial con reglas vigentes salvo que el usuario pregunte por revisiones.
        requests_history = self._query_requests_document_history(query)
        sparse_hits = [
            hit for hit in self._sparse_search(query, top_k=25)
            if hit[1] >= 0.05
            and (requests_history or not self._is_version_history_passage(hit[0]))
        ]
        clause_hits = self._clause_sparse_search(query, top_k=25, exclude_history=not requests_history)
        if domain_query and domain_query.strip().lower() != query.strip().lower():
            domain_clause_hits = self._clause_sparse_search(domain_query, top_k=25, exclude_history=not requests_history)
            if domain_clause_hits:
                merged_clause = dict(clause_hits)
                for pid, sc in domain_clause_hits:
                    if sc > merged_clause.get(pid, 0.0):
                        merged_clause[pid] = sc
                clause_hits = sorted(merged_clause.items(), key=lambda x: x[1], reverse=True)[:25]
        dense_hits = [
            hit for hit in self._dense_search(query, top_k=25)
            if requests_history or not self._is_version_history_passage(hit[0])
        ]

        # 3. Domain Grounding & Dual-channel verification
        # Verificación de anclaje de dominio: al menos un término sustantivo directo de la consulta
        # (excluyendo expansiones ontológicas globales de shido/falta) debe pertenecer al vocabulario del corpus,
        # o bien formularse una referencia verificable a una página física del SOR 2026-08 (1 a 298).
        # Se excluyen términos genéricos transversales (rules, rule, system, systems, falta, personal, libre, sancion)
        # para evitar que consultas OOD de otros deportes (e.g. básquetbol) superen el umbral.
        GENERIC_WORDS = {"rules", "rule", "system", "systems", "faltas", "personal", "personales", "libre", "libres"}
        vocab = self.sparse_index.get("idf", {})
        
        # Evaluar anclaje directo de la consulta original
        clean_q_direct = query.lower().replace("á", "a").replace("é", "e").replace("í", "i").replace("ó", "o").replace("ú", "u").replace("ñ", "n")
        raw_direct_tokens = re.findall(r"\b[a-zA-Z0-9_\-]{2,}\b", clean_q_direct)
        direct_tokens = [t for t in raw_direct_tokens if t not in STOPWORDS]
        substantive_in_vocab = {t for t in direct_tokens if t in vocab and not t.isdigit() and t not in GENERIC_WORDS}
        for t in direct_tokens:
            if t in self.SPANISH_TO_ENGLISH_SYNONYMS and t not in GENERIC_WORDS:
                for s in self.SPANISH_TO_ENGLISH_SYNONYMS[t].split():
                    if s in vocab and s not in GENERIC_WORDS:
                        substantive_in_vocab.add(s)

        JUDO_TECHNICAL_IMMUNITY = {
            "descalificacion", "sancion", "inmovilizacion", "shido",
            "hansoku-make", "osaekomi", "duracion", "combate",
            "pesaje", "tatami", "puente", "cabeza", "repesca",
            "insulto", "insulta", "agresion", "agresión", "agrede",
            "antideportiva", "reverse", "seoi-nage", "seoinage",
            "veterano", "veteranos", "master", "masters", "veteran", "veterans",
            "antidopaje", "dopaje", "doping", "anti-doping",
            "disciplinario", "disciplinaria", "disciplinary",
            "entrenador", "entrenadores", "coach", "coaches", "vestimenta",
            "saludo", "saludos", "saludar", "reverencia", "equipo", "equipos", "mixto", "mixtos",
            "tolerancia", "presentarse", "presenta", "comparecer", "comparecencia", "incomparecencia",
            "simultanea", "simultaneo", "simultaneas", "fusen-gachi", "fusengachi"
        }
        for t in raw_direct_tokens:
            if t in JUDO_TECHNICAL_IMMUNITY:
                substantive_in_vocab.add("judo_technical_anchor")

        page_refs = re.findall(r'\b(?:p[aá]gina|p[aá]g\.?|page)\s*(\d+)\b', query, re.IGNORECASE)
        has_valid_page_ref = any(1 <= int(p) <= 298 for p in page_refs)

        # Evaluacion BK-01: Negative Domain Anchor Scoring
        neg_anchor_result = None
        if self.enable_negative_domain_anchors or self.shadow_mode_negative_anchors or self.enable_ood_detector:
            # Phase 6 (C1): negative-domain anchors describe the user's own words. When the retrieval
            # query is a translation/projection, score the original query so that vocabulary injected
            # by the translation (e.g. 'penalty') cannot by itself mark a judo question as another sport.
            neg_anchor_result = NegativeDomainAnchorScorer.score_negative_domain(domain_query or query)
            # En modo activo (no solo shadow), si se confirma OOD negativo inequívoco sin inmunidad de judo:
            if self.enable_negative_domain_anchors and not self.shadow_mode_negative_anchors:
                if neg_anchor_result.is_ood and not has_valid_page_ref:
                    return {
                        "status": "ABSTAIN",
                        "reason": "OUT_OF_DOMAIN",
                        "message": f"Consulta identificada fuera del dominio Judo por anclas negativas de {', '.join(neg_anchor_result.detected_domains)}.",
                        "evidence": [],
                        "related_passages": [],
                        "operating_mode": self.operating_mode,
                        "degradation_reason": self.degradation_reason,
                        "source_sha256_verified": self.source_sha256_verified,
                        "negative_domain_metrics": neg_anchor_result.model_dump()
                    }

        # OOD Detector (Phase 3 continuous metric abstention if enabled)
        if self.enable_ood_detector and self.ood_detector:
            top_dense = dense_hits[0][1] if dense_hits else 0.0
            top_sparse = sparse_hits[0][1] if sparse_hits else 0.0
            ood_eval = self.ood_detector.evaluate_grounding(query, sparse_top=top_sparse, dense_top=top_dense)
            is_negative_ood = bool(neg_anchor_result and neg_anchor_result.is_ood)
            if not ood_eval.get("is_in_domain", True) and not has_valid_page_ref and (is_negative_ood or not substantive_in_vocab):
                return {
                    "status": "ABSTAIN",
                    "reason": "OUT_OF_DOMAIN",
                    "message": "Sin evidencia normativa certificada en el SOR 2026-08 para los términos consultados.",
                    "evidence": [],
                    "related_passages": [],
                    "operating_mode": self.operating_mode,
                    "degradation_reason": self.degradation_reason,
                    "source_sha256_verified": self.source_sha256_verified,
                    "ood_metrics": ood_eval,
                    "shadow_negative_metrics": neg_anchor_result.model_dump() if neg_anchor_result else None
                }

        if not substantive_in_vocab and not has_valid_page_ref and (not dense_hits or dense_hits[0][1] < 0.45):
            return {
                "status": "ABSTAIN",
                "reason": "OUT_OF_DOMAIN",
                "message": "Sin evidencia normativa certificada en el SOR 2026-08 para los términos consultados.",
                "evidence": [],
                "related_passages": [],
                "operating_mode": self.operating_mode,
                "degradation_reason": self.degradation_reason,
                "source_sha256_verified": self.source_sha256_verified
            }

        # Si no hay anclaje léxico suficiente ni referencia a página válida, la similitud densa debe ser claramente relevante (>0.35)
        if not sparse_hits and not clause_hits and not has_valid_page_ref and (not dense_hits or dense_hits[0][1] < 0.35):
            return {
                "status": "ABSTAIN",
                "reason": "OUT_OF_DOMAIN",
                "message": "Sin evidencia normativa certificada en el SOR 2026-08 para los términos consultados.",
                "evidence": [],
                "related_passages": [],
                "operating_mode": self.operating_mode,
                "degradation_reason": self.degradation_reason,
                "source_sha256_verified": self.source_sha256_verified
            }

        k_rrf = 60
        rrf_scores = {}
        for rank, (pid, score) in enumerate(sparse_hits, 1):
            rrf_scores[pid] = rrf_scores.get(pid, 0.0) + (1.2 / (k_rrf + rank))

        for rank, (pid, score) in enumerate(dense_hits, 1):
            rrf_scores[pid] = rrf_scores.get(pid, 0.0) + (1.0 / (k_rrf + rank))

        for rank, (pid, score) in enumerate(clause_hits, 1):
            rrf_scores[pid] = rrf_scores.get(pid, 0.0) + (0.9 / (k_rrf + rank))

        # Recompensa por concordancia multi-canal (documento denso+disperso o clausula de alta precision)
        sparse_map = dict(sparse_hits)
        dense_map = dict(dense_hits)
        clause_map = dict(clause_hits)
        top_clause_pids = {pid for pid, sc in clause_hits[:3] if sc >= 0.27}
        clause_rescue_pids = {pid for pid, sc in clause_hits[:2] if sc >= 0.27}
        for pid in rrf_scores:
            if (pid in sparse_map and pid in dense_map) or pid in top_clause_pids:
                # Si un pasaje extenso gana el top-2 de precision por clausula pero quedo fuera del canal denso
                # por dilucion de pagina larga, compensar solo el termino RRF denso faltante (~1/(k+6)).
                base = rrf_scores[pid] + (0.015 if (pid in clause_rescue_pids and pid not in dense_map) else 0.0)
                rrf_scores[pid] = (base + 0.035) * 1.35
            elif pid in sparse_map and sparse_map[pid] >= 0.20:
                rrf_scores[pid] += 0.035

        # Mision 8C (RRE_UNIT_RETRIEVAL=1): canal de unidades article_units_v2 agregado a sus pasajes SOR.
        self.last_unit_retrieval = None
        q_embeddings = None
        if self.unit_index is not None or self.parent_child is not None:
            q_embeddings = self._query_embeddings(query)
        if self.unit_index is not None:
            ranked_units = self.unit_index.rank_units(tokens, q_embeddings)
            unit_passages = self.unit_index.passage_scores(ranked_units)
            for pid, score in unit_passages.items():
                rrf_scores[pid] = rrf_scores.get(pid, 0.0) + UNIT_CHANNEL_WEIGHT * score
            self.last_unit_retrieval = {"units": ranked_units[:UNIT_TOP_UNITS], "passage_scores": unit_passages}

        # M9b (RRE_PARENT_CHILD=1): hijos (BM25 + denso) -> padre completo -> remisiones; los padres SOR puntuan
        # sus pasajes del corpus y los de nivel 2-3 viajan aparte como contexto auxiliar.
        pc_result = None
        if self.parent_child is not None:
            # M10a: estratos por rol, union bilingue BM25 y variantes conceptuales EN para el canal denso.
            pc_result = self.parent_child.search(
                query, q_embeddings or (), ref_depth=PC_REF_DEPTH if pc_ref_depth is None else pc_ref_depth,
                variants=self._parent_child_variants(query, domain_query, q_embeddings),
                aux_top=PC_AUX_TOP if pc_aux_top is None else pc_aux_top)
            for pid, score in pc_result["passage_scores"].items():
                if pid in self.passages_by_id and (requests_history or not self._is_version_history_passage(pid)):
                    rrf_scores[pid] = rrf_scores.get(pid, 0.0) + parent_child_weight() * score

        # Prioritise substantive operational articles over Appendix H1.1 (Document Version History)
        # when query does not specifically request history/amendments
        is_history_query = any(w in query.lower() for w in ["history", "historial", "version", "cambio", "modificacion"])
        if not is_history_query:
            for pid in rrf_scores:
                p = self.passages_by_id.get(pid)
                if p and _onto.article_family(p.get("article_id")) == _onto.HISTORY_APPENDIX:
                    rrf_scores[pid] *= 0.40

        # RRE_TOPIC_BOOSTS=0 (auditoria de generalizacion): el bloque siguiente, hasta "Controlled exact normative
        # code", ajusta puntuaciones por palabras clave de la consulta hacia pasajes y paginas FIJOS (reglas
        # particulares). Con el flag a 0 se anula su efecto para medir la recuperacion general sin ellas.
        _scores_before_topic_rules = dict(rrf_scores)

        # Recompensa específica de frontera normativa (osaekomi / ne-waza sobrepasando área de seguridad o fuera del área de combate)
        clean_q_lower = query.lower()
        has_boundary_term = any(w in clean_q_lower for w in ["seguridad", "safety", "limite", "limit", "sobrepasa", "beyond", "exterior"])
        has_outside_contest = any(w in clean_q_lower for w in ["fuera", "outside"]) and any(w in clean_q_lower for w in ["combate", "contest", "area", "tatami"])
        has_osaekomi_term = any(w in clean_q_lower for w in ["osaekomi", "inmovilizacion", "inmovilización"])
        has_newaza_term = any(w in clean_q_lower for w in ["ne-waza", "newaza", "suelo", "kansetsu", "shime", "agarre"])

        # F5: las senales de tema apuntan a anclas estructurales (articulo + concepto del texto, ver
        # normative_ontology.TOPIC_ANCHORS), nunca a identificadores de pasaje ni a numeros de pagina.
        if has_boundary_term and has_osaekomi_term:
            # Art. 17: Ippon/Sore-made cuando la inmovilizacion sobrepasa el area de seguridad
            self._boost_anchor(rrf_scores, "osaekomi_safety_area", 0.12)
        elif has_boundary_term and has_newaza_term:
            # Ne-waza / kansetsu / shime fuera del area de seguridad (protocolo de consulta)
            self._boost_anchor(rrf_scores, "newaza_outside_safety_area", 0.08)
        elif has_outside_contest and has_newaza_term:
            # Art. 5: validez del ne-waza continuado fuera del area de combate
            self._boost_anchor(rrf_scores, "newaza_outside_contest_area", 0.10)

        # Controlled topical alignment for equipment regulations (Appendix C)
        clean_q_lower = query.lower()
        is_boundary_newaza = any(w in clean_q_lower for w in ["fuera", "outside", "seguridad", "safety", "limite", "límite", "continuidad"]) and any(w in clean_q_lower for w in ["ne-waza", "newaza", "suelo", "osaekomi"])
        is_kumikata_grip_query = not is_boundary_newaza and any(w in clean_q_lower for w in [
            "agarre", "agarres", "agarrar", "kumikata", "kumi-kata", "grip", "grips",
            "cross grip", "pocket grip", "pistol grip", "same-side", "belt grip",
            "inside sleeve", "bocamanga", "interlocking", "dedos entrelazados", "entrelazar",
            "leg grabbing", "romper", "ruptura", "bloqueo", "posicion encorvada", "posición encorvada",
            "brazos rigidos", "brazos rígidos", "bending position", "blocking attitude"
        ])
        is_belt_query = any(w in clean_q_lower for w in ["cinturon", "cinturón", "belt"]) and not is_kumikata_grip_query
        is_judogi_color_query = any(w in clean_q_lower for w in ["color", "colores", "colour", "colours"]) and any(w in clean_q_lower for w in ["judogi", "traje", "uniforme"]) and not is_belt_query
        is_sleeve_query = any(w in clean_q_lower for w in ["manga", "mangas", "sleeve", "sleeves", "sokuteiki"]) and not is_kumikata_grip_query
        is_mark_query = any(w in clean_q_lower for w in ["marca", "marcas", "parche", "parches", "dorsal", "dorsales", "patch", "logo", "advertising", "publicidad", "emblema"])

        if is_belt_query:
            for pid in rrf_scores:
                p = self.passages_by_id.get(pid)
                if p:
                    text_p = p.get("text_original", "").lower()
                    head_p = " ".join(p.get("heading_path", [])).lower()
                    if any(term in text_p for term in ["belt of a colour", "red and white belt", "belt label can be red"]):
                        rrf_scores[pid] += 0.08
                    elif "belt" in head_p or "belt" in text_p:
                        rrf_scores[pid] += 0.02
                    if "judogi colour" in head_p:
                        rrf_scores[pid] -= 0.06
        elif is_judogi_color_query:
            for pid in rrf_scores:
                p = self.passages_by_id.get(pid)
                if p:
                    head_p = " ".join(p.get("heading_path", [])).lower()
                    text_p = p.get("text_original", "").lower()
                    if "judogi colour" in head_p or "c1.9" in head_p:
                        rrf_scores[pid] += 0.08
                    if "uniform colour" in text_p:
                        rrf_scores[pid] += 0.03
        elif is_sleeve_query:
            for pid in rrf_scores:
                p = self.passages_by_id.get(pid)
                if p:
                    head_p = " ".join(p.get("heading_path", [])).lower()
                    text_p = p.get("text_original", "").lower()
                    if "size" in head_p or "c1.10" in head_p:
                        rrf_scores[pid] += 0.06
                    if "sleeve" in text_p or "sokuteiki" in text_p:
                        rrf_scores[pid] += 0.03
        elif is_mark_query:
            for pid in rrf_scores:
                p = self.passages_by_id.get(pid)
                if p:
                    head_p = " ".join(p.get("heading_path", [])).lower()
                    if any(h in head_p for h in ["logo", "marking", "backnumber", "advertising", "emblem", "label"]):
                        rrf_scores[pid] += 0.06

        # Controlled topical alignment for head actions (Appendix D Refereeing Rules)
        has_bridge_term = any(w in clean_q_lower for w in ["puente", "bridge"])
        has_hansoku_term = any(w in clean_q_lower for w in ["hansoku", "hansoku-make", "hansokumake", "descalificacion", "descalificación", "directo"])
        # M18: «cabeza(s) de serie» (seeding) no es la cabeza del atleta: la deteccion lee la consulta con el glosario.
        has_head_term = any(w in apply_term_glossary(clean_q_lower)
                            for w in ["cabeza", "head", "craneo", "cráneo", "cervical", "cuello"]) or has_bridge_term
        is_cadet_specific = any(w in clean_q_lower for w in ["cadet", "cadete", "cadetes", "u18", "sub18", "sub-18"])
        is_senior_junior_specific = any(w in clean_q_lower for w in ["senior", "seniors", "junior", "juniors", "adulto", "adultos"])
        is_dive_specific = any(w in clean_q_lower for w in ["dive", "diving", "clavado", "clavar", "zambullida", "buceo", "somersault"])
        is_bridge_specific = has_bridge_term
        is_defense_specific = any(w in clean_q_lower for w in ["defensa", "defender", "defiende", "defend", "defence", "defense", "defensive", "escapar", "escape", "evitar"])
        is_throw_by_tori = any(w in clean_q_lower for w in ["proyectar", "proyeccion", "proyección", "lanzar", "lanzamiento", "throw", "tori"])
        is_concussion_specific = any(w in clean_q_lower for w in ["conmocion", "conmoción", "concussion", "trauma", "inhabilitacion", "inhabilitación", "suspension", "suspensión", "dias", "días", "days"])
        asks_gesture = any(w in clean_q_lower for w in ["gesto", "gesture", "senal", "señal"])

        if has_head_term:
            # 1. Regla General de Puente de Uke (Art. 14.2, Págs. 166-167): evaluado como Ippon por seguridad cervical
            if is_bridge_specific or is_defense_specific:
                self._boost_anchor(rrf_scores, "uke_bridge", 0.12 if not is_cadet_specific else 0.07, inject=0.025)

            # 2. Regla de Head Diving / Hansoku-make por técnica de cabeza (Art. 18.2.1 / 18.2.2, Pág. 190)
            if is_dive_specific or is_throw_by_tori or has_hansoku_term or (not is_defense_specific and not is_concussion_specific):
                bonus = 0.14 if has_hansoku_term else (0.11 if not is_cadet_specific else 0.06)
                for pid in self._anchor_pids("head_diving"):
                    extra = 0.03 if str(self.passages_by_id[pid].get("article_id")) == "Article 18.2.1" else 0.0
                    rrf_scores[pid] = rrf_scores.get(pid, 0.025) + bonus + extra

            # 4. Atenuación de pasajes irrelevantes cuando se indaga sobre arbitraje de cabeza en combate
            if not is_concussion_specific:
                concussion_pids = set(self._anchor_pids("concussion_medical"))
                for pid in list(rrf_scores):
                    p = self.passages_by_id.get(pid)
                    if p:
                        if pid in concussion_pids:
                            rrf_scores[pid] *= 0.65
                        elif not asks_gesture and _onto.is_gesture_passage(p):
                            rrf_scores[pid] *= 0.70

        # Reglas Específicas de Cadetes (Art. 18.1.4, Págs. 188-189): evaluadas independientemente de mención de cabeza
        if is_cadet_specific or ((is_defense_specific or is_throw_by_tori or is_senior_junior_specific) and has_head_term):
            is_reverse_seoi = any(w in clean_q_lower for w in ["reverse", "seoi-nage", "seoi", "inversa"])
            # Art. 18.1.4: el pasaje del seoi-nage inverso o el de las demas restricciones de cadetes
            for pid in self._anchor_pids("cadet_reverse_seoi" if is_reverse_seoi else "cadet_head"):
                rrf_scores.setdefault(pid, 0.035)
            reverse_pids = set(self._anchor_pids("cadet_reverse_seoi"))
            for pid in set(self._anchor_pids("cadet_head")) | reverse_pids:
                if pid in rrf_scores:
                    if pid in reverse_pids:
                        rrf_scores[pid] += 0.22 if is_reverse_seoi else 0.04
                    else:
                        rrf_scores[pid] += 0.18 if (is_cadet_specific and not is_reverse_seoi) else 0.08

            # Dampen general contest area (Art. 5) when querying cadet technique restrictions (never dampen contest duration Art. 6 or osaekomi Art. 7)
            is_duration_or_time_query = any(w in clean_q_lower for w in ["dura", "duration", "tiempo", "time", "minuto", "minute", "osaekomi", "segundo", "second"])
            if not is_duration_or_time_query and not any(w in clean_q_lower for w in ["area", "área", "zona", "fuera", "outside", "border"]):
                for pid in list(rrf_scores):
                    p = self.passages_by_id.get(pid)
                    if p:
                        art = str(p.get("article_id", "")).lower()
                        # Only dampen Article 5 (Contest area), never Article 6 (Duration) or Article 7 (Osaekomi)
                        if "article 5" in art:
                            rrf_scores[pid] *= 0.20

        # Reglas de Conducta, Ética, Insultos, Agresiones y Actos contra el Espíritu del Judo (Art. 18.2.2, Págs. 190, 193)
        has_conduct_term = any(w in clean_q_lower for w in [
            "insult", "insulto", "insultos", "insulta", "agresion", "agresión", "agrede",
            "derogatory", "spirit of judo", "espiritu del judo", "espíritu del judo",
            "antideportiva", "antideportivo", "anti-judo", "violencia", "conducta"
        ])
        if has_conduct_term:
            # Art. 18.2.2: actos contra el espiritu del judo
            self._boost_anchor(rrf_scores, "spirit_of_judo", 0.22, inject=0.040)
            # Atenuar solo los gestos arbitrales (art. 4, por articulo/encabezado). Ya no se penalizan por pagina el
            # art. 3, el art. 5 (zonas validas), el art. 11 (Mate), el art. 17 (osaekomi) ni el art. 18.
            for pid in list(rrf_scores):
                p = self.passages_by_id.get(pid)
                if p and _onto.is_gesture_passage(p):
                    rrf_scores[pid] *= 0.10

        # Controlled topical alignment for kumikata and illegal moves (Article 18.1.2, Págs. 178-185)
        if is_kumikata_grip_query:
            is_pocket_pistol = any(w in clean_q_lower for w in ["pocket", "pistol"])
            is_cross_grip = any(w in clean_q_lower for w in ["cross", "cruzado"])
            is_bending_or_blocking = any(w in clean_q_lower for w in ["encorvada", "bloqueo", "rigido", "rígido", "rigidos", "rígidos", "bending", "blocking"])
            is_under_belt = any(w in clean_q_lower for w in ["muslo", "cinturon", "cinturón"]) and not any(w in clean_q_lower for w in ["manga", "sleeve", "bocamanga"])
            is_leg_grabbing = any(w in clean_q_lower for w in ["pierna", "pantalon", "pantalón"]) and any(w in clean_q_lower for w in ["agarrar", "tocar", "sancion", "sanción", "falta", "grabbing"])
            is_breaking_grips = any(w in clean_q_lower for w in ["romper", "ruptura", "soltando", "liberando", "conservando", "dos manos"])
            is_inside_sleeve_or_trouser = any(w in clean_q_lower for w in ["bocamanga", "sleeve", "trouser", "pantalon", "pantalón", "dentro"]) and any(w in clean_q_lower for w in ["dentro", "inside", "bocamanga"])
            is_interlocking = any(w in clean_q_lower for w in ["interlocking", "entrelazados", "entrelazar"]) or ("dedos" in clean_q_lower and any(w in clean_q_lower for w in ["continuamente", "sanciona", "sanción", "interlocking"]))

            asks_sizing = any(w in clean_q_lower for w in ["sokuteiki", "tamano", "tamaño", "medida", "medidas", "calibrador"])
            pistol_pids = set(self._anchor_pids("grip_pistol_pocket_cross"))
            belt_pids = set(self._anchor_pids("grip_under_belt"))
            leg_pids = set(self._anchor_pids("grip_leg_trousers"))
            sleeve_pids = set(self._anchor_pids("grip_break_inside_interlock"))
            for pid in list(rrf_scores):
                p = self.passages_by_id.get(pid)
                if not p:
                    continue
                art = str(p.get("article_id", "")).lower()
                family = _onto.article_family(p.get("article_id"))

                # Dampen referee gestures when asking about substantive illegal moves (art. 4, not a page range)
                if _onto.is_gesture_passage(p) and not asks_gesture:
                    rrf_scores[pid] *= 0.20

                # Dampen the judogi appendix (C1: sizing, sokuteiki, labels) when asking about combat grips
                if (family == _onto.JUDOGI_APPENDIX or "size" in " ".join(p.get("heading_path") or []).lower()) and not asks_sizing:
                    rrf_scores[pid] *= 0.20

                # Dampen glossary / terminology and version-history appendices
                if family in (_onto.GLOSSARY_APPENDIX, _onto.HISTORY_APPENDIX):
                    rrf_scores[pid] *= 0.20

                # Boost Article 18.1.2
                if "18.1.2" in art:
                    rrf_scores[pid] *= 1.40

                    # Concept affinity inside the article (text of the passage, not its page)
                    if (is_pocket_pistol or is_cross_grip or is_bending_or_blocking) and pid in pistol_pids:
                        rrf_scores[pid] += 0.25
                    elif is_under_belt and pid in belt_pids:
                        rrf_scores[pid] += 0.25
                    elif is_leg_grabbing and pid in leg_pids:
                        rrf_scores[pid] += 0.18
                    elif (is_breaking_grips or is_inside_sleeve_or_trouser or is_interlocking) and pid in sleeve_pids:
                        rrf_scores[pid] += 0.25

        if os.environ.get("RRE_TOPIC_BOOSTS", "1").strip() == "0":
            rrf_scores = _scores_before_topic_rules

        # Controlled exact normative code and title alignment signal
        if self.enable_code_matching:
            code_matches = re.findall(r'\b(?:article\s*(\d+)|([a-z]{1,2}\d+(?:\.\d+)*|\d+(?:\.\d+)+))\b', query, re.IGNORECASE)
            query_codes = [m[0] or m[1] for m in code_matches]
            if query_codes:
                query_substantive = {t for t in tokens if not any(t.lower() in c.lower() or c.lower() in t.lower() for c in query_codes)}
                for p in self.passages:
                    pid = p["passage_id"]
                    p_art = str(p.get("article_id", "")).lower()
                    p_heading = str(p.get("heading_path", [""])[0]).lower()
                    for c in query_codes:
                        c_low = c.lower()
                        if p_art == c_low or p_heading.startswith(c_low + " ") or p_heading == c_low:
                            if query_substantive:
                                p_text_words = set(re.findall(r"\b[a-zA-Z0-9_\-]{2,}\b", p.get("text_original", "").lower()))
                                if query_substantive & p_text_words:
                                    rrf_scores[pid] = rrf_scores.get(pid, 0.0) + 0.05
                            else:
                                # Standalone code query: prefer passages with real content
                                if len(p.get("text_original", "").strip()) >= 100:
                                    rrf_scores[pid] = rrf_scores.get(pid, 0.0) + 0.05

        # Explicit physical page reference routing & normative substantive linking
        page_matches = re.findall(r'\b(?:p[aá]gina|p[aá]g\.?|page)\s*(\d+)\b', query, re.IGNORECASE)
        if page_matches:
            target_page = int(page_matches[0])

            for p in self.passages:
                if p.get("pdf_page_index") == target_page:
                    pid = p["passage_id"]
                    # Strong boost to place the queried physical page first in evidence
                    rrf_scores[pid] = rrf_scores.get(pid, 0.0) + 0.10
                    p_art = str(p.get("article_id", "")).lower()
                    if p_art in FIGURE_SECTION_MAP:
                        for sub_pid in FIGURE_SECTION_MAP[p_art]:
                            if sub_pid in self.passages_by_id:
                                # Substantive rule gets high score to accompany the visual template
                                rrf_scores[sub_pid] = rrf_scores.get(sub_pid, 0.0) + 0.08

        # 4. Strict Abstention on domain irrelevance
        if not rrf_scores:
            return {
                "status": "ABSTAIN",
                "reason": "OUT_OF_DOMAIN",
                "message": "Sin evidencia normativa certificada en el SOR 2026-08.",
                "evidence": [],
                "related_passages": [],
                "operating_mode": self.operating_mode,
                "degradation_reason": self.degradation_reason,
                "source_sha256_verified": self.source_sha256_verified
            }

        # Reducir el peso de tablas/glosarios auxiliares: no deben desplazar evidencia normativa contextual.
        # El peso base sigue determinado por la pertinencia léxica y semántica, no por ser un encabezado "Article".
        if not requests_history:
            for pid in list(rrf_scores):
                passage = self.passages_by_id.get(pid, {})
                headings = [str(h).strip().lower() for h in passage.get("heading_path", [])]
                if any("penalty codes" in heading or "glossary" in heading for heading in headings):
                    rrf_scores[pid] *= 0.80

        # Phase 3: Referee Command Disambiguator (if enabled)
        if self.enable_referee_disambiguation:
            ref_analysis = RefereeCommandDisambiguator.analyze_query(query)
            if ref_analysis.get("intent_type") != "NONE":
                rrf_scores = RefereeCommandDisambiguator.apply_disambiguation(rrf_scores, self.passages_by_id, ref_analysis)

        # Phase 3: valoracion de caidas laterales -> ancla estructural F5 (articulo de waza-ari/yuko con los criterios
        # de caida de lado y grados; normative_ontology.TOPIC_ANCHORS), nunca identificadores de pasaje.
        if self.enable_semantic_ranker:
            clean_q = query.lower()
            is_lateral_scoring = any(w in clean_q for w in ["costado", "perpendicular", "lateral", "90"]) and any(w in clean_q for w in ["puntuacion", "puntuación", "score", "valoracion", "valora", "cae", "caida"])
            if is_lateral_scoring:
                self._boost_anchor(rrf_scores, "lateral_landing_score", 0.12, inject=0.0)

        # Phase 3: Normative Semantic Ranker (if enabled)
        if self.enable_semantic_ranker:
            rrf_scores = NormativeSemanticRanker.rerank_scores(query, rrf_scores, self.passages_by_id)

        ranked_pids = sorted(rrf_scores.items(), key=lambda x: x[1], reverse=True)
        # Fase 11 - R3: con la preferencia de ambito activa se forma un conjunto de hasta POOL candidatos
        # (mismo filtrado y deduplicacion) que se reordena y despues se recorta a top_k.
        scope_info = None
        pool_k = top_k
        if self.scope_preference is not None and self.scope_preference.available:
            from src.scope_preference import POOL
            pool_k = max(top_k, POOL)
        top_seeds = []
        seen_texts = []
        for pid, score in ranked_pids:
            if score < min_confidence:
                continue
            p = self.passages_by_id.get(pid)
            if not p:
                continue
            raw_t = p.get("text_original", "").strip()
            is_dup = False
            for prev_t in seen_texts:
                if raw_t == prev_t:
                    is_dup = True
                    break
                if len(raw_t) > 100 and len(prev_t) > 100:
                    shorter, longer = (raw_t, prev_t) if len(raw_t) <= len(prev_t) else (prev_t, raw_t)
                    if shorter in longer and len(shorter) / len(longer) > 0.85:
                        is_dup = True
                        break
            if is_dup and len(top_seeds) >= 1:
                continue
            top_seeds.append(pid)
            seen_texts.append(raw_t)
            if len(top_seeds) >= pool_k:
                break

        if pool_k != top_k:
            parts = self.scope_preference.query_parts(domain_query or query, query)
            before = list(top_seeds[:top_k])
            top_seeds = self.scope_preference.rerank(
                top_seeds, parts, lambda x: self.passages_by_id.get(x, {}).get("pdf_page_index"))[:top_k]
            scope_info = {"applied": bool(parts), "parts": sorted(parts), "beta": self.scope_preference.beta,
                          "changed_top_k": before != top_seeds}

        champions_info = None
        if channel_champions_enabled() and top_seeds:
            top_seeds, champions_info = self._reserve_channel_champions(
                top_seeds, sparse_hits, dense_hits, top_k, clause_hits=clause_hits
            )

        if not top_seeds:
            return {
                "status": "ABSTAIN",
                "reason": "BELOW_CONFIDENCE_THRESHOLD",
                "message": "La evidencia recuperada no alcanza el umbral de certeza requerido.",
                "evidence": [],
                "related_passages": [],
                "operating_mode": self.operating_mode,
                "degradation_reason": self.degradation_reason,
                "source_sha256_verified": self.source_sha256_verified
            }

        # 5. Build structured evidence records
        evidence_list = []
        for pid in top_seeds:
            p = self.passages_by_id.get(pid)
            if p:
                if self.enable_chunk_stitching and self.stitcher:
                    stitched = self.stitcher.stitch_evidence(p)
                    rec = {
                        'passage_id': pid,  # Preserva KUN semilla como primario
                        'title': p.get('heading_path', [''])[0] if p.get('heading_path') else f"Articulo {p.get('article_id')}",
                        'article_id': p.get('article_id'),
                        'page': p.get('pdf_page_index'),
                        'score': round(rrf_scores[pid], 4),
                        'source_url': f"{p.get('source_url', '')}#page={p.get('pdf_page_index')}",
                        'text_original': stitched.get('text_original', p.get('text_original', '')),
                        'is_seed': True,
                        'is_stitched': stitched.get('is_stitched', False),
                        'composite_kun': stitched.get('composite_kun'),
                        'source_spans': stitched.get('source_spans', []),
                        'stitched_kuns': stitched.get('stitched_kuns', [pid]),
                        'is_partial_reconstruction': stitched.get('is_partial_reconstruction', False)
                    }
                    if stitched.get('reconstruction_note'):
                        rec['reconstruction_note'] = stitched['reconstruction_note']
                else:
                    rec = {
                        'passage_id': pid,
                        'title': p.get('heading_path', [''])[0] if p.get('heading_path') else f"Articulo {p.get('article_id')}",
                        'article_id': p.get('article_id'),
                        'page': p.get('pdf_page_index'),
                        'score': round(rrf_scores[pid], 4),
                        'source_url': f"{p.get('source_url', '')}#page={p.get('pdf_page_index')}",
                        'text_original': p.get('text_original', ''),
                        'is_seed': True,
                        'is_stitched': False,
                        'source_spans': [{
                            'kun': pid,
                            'page': p.get('pdf_page_index'),
                            'url': f"{p.get('source_url', '')}#page={p.get('pdf_page_index')}"
                        }]
                    }
                evidence_list.append(rec)

        # 6. Graph-Guided Cross-Reference Expansion
        related_passages = []
        if expand_graph:
            seen_targets = set(top_seeds)
            for pid in top_seeds:
                neighbors = self.graph_adj.get(pid, [])
                for n in neighbors:
                    tgt = n["target"]
                    if tgt not in seen_targets and tgt in self.passages_by_id:
                        seen_targets.add(tgt)
                        tp = self.passages_by_id[tgt]
                        related_passages.append({
                            "passage_id": tgt,
                            "source_seed": pid,
                            "relation": n["relation"],
                            "article_id": tp.get("article_id"),
                            "page": tp.get("pdf_page_index"),
                            "title": tp.get("heading_path", [""])[0] if tp.get("heading_path") else f"Art. {tp.get('article_id')}",
                            "source_url": f"{tp.get('source_url', '')}#page={tp.get('pdf_page_index')}",
                            "text_original": tp.get("text_original", "")
                        })

        # 7. Multisource Sidecar Shadow Mode Execution (Fase 4.2.3)
        # Se ejecuta en paralelo / segundo plano sin tocar jamás 'evidence_list', 'related_passages', ni modificar las respuestas canónicas.
        if self.enable_shadow_mode_multisource:
            self._execute_shadow_sidecar_retrieval(query, evidence_list)

        result = {
            "status": "SUCCESS",
            "query": query,
            "evidence": evidence_list,
            "related_passages": related_passages[:3],
            "clause_hits": [{"passage_id": pid, "score": round(sc, 4)} for pid, sc in clause_hits[:5]],
            "operating_mode": self.operating_mode,
            "degradation_reason": self.degradation_reason,
            "source_sha256_verified": self.source_sha256_verified,
            "scope_preference": scope_info,
            "channel_champions": champions_info,
        }
        if self.parent_child is not None:
            result["parent_child"] = self._parent_child_payload(evidence_list, pc_result)
        return result

    def _parent_child_payload(self, evidence_list, pc_result):
        """M9b: padre completo de cada pasaje de evidencia, remisiones (cross_references) y contexto de nivel 2-3."""
        channel = self.parent_child
        ranked = {p["chunk_id"]: p for p in (pc_result or {}).get("parents", [])}
        ev_ids = [ev.get("passage_id") for ev in evidence_list if isinstance(ev, dict) and ev.get("passage_id")]
        parents, seen = [], set()
        for ev in evidence_list:
            pid = ev.get("passage_id") if isinstance(ev, dict) else None
            chunk_ids = channel.passage_parents.get(pid, [])
            # Solo los padres que el canal situo para esta consulta; si ninguno, todos los del pasaje.
            chosen = [c for c in chunk_ids if c in ranked] or chunk_ids
            ev["parent_chunk_ids"] = list(chosen)
            for cid in chosen:
                if cid not in seen:
                    seen.add(cid)
                    ctx = channel.index.parent_context(cid, ranked.get(cid, {}).get("score", 0.0),
                                                       ranked.get(cid, {}).get("reasons", ()))
                    ctx["passage_ids"] = channel.parent_passages.get(cid, [])
                    parents.append(ctx)
        expansion, added = [], set(ev_ids)
        for pid in ev_ids:
            for target, via in channel.referenced_passages(pid)[:PC_EXPANSION_PER_PASSAGE]:
                if target not in added and target in self.passages_by_id:
                    added.add(target)
                    expansion.append({"passage_id": target, "source_passage_id": pid, "via_parent": via})
        return {"note": self.parent_child_note, "parents": parents, "cross_reference_expansion": expansion,
                "auxiliary": (pc_result or {}).get("auxiliary", []), "admission": (pc_result or {}).get("admission"),
                "variants": (pc_result or {}).get("variants", [])}

    def _is_eligible_channel_champion(self, passage_id: str) -> bool:
        """Verifica que un candidato a campeón supere el umbral mínimo de caracteres netos (>= CH_MIN_NET_CHARS)."""
        p = self.passages_by_id.get(passage_id)
        if not p:
            return False
        raw = p.get("text_original", "") or p.get("text", "")
        return len(champion_net_text(raw)) >= CH_MIN_NET_CHARS

    def _reserve_channel_champions(self, seeds, sparse_hits, dense_hits, top_k, clause_hits=None):
        """R1: garantiza que el paquete final contenga el pasaje que cada canal situa en cabeza. Sustituye a los
        ultimos del paquete (nunca a otro campeon) y omite textos duplicados o fragmentos con menos de
        CH_MIN_NET_CHARS caracteres netos tras descontar cabeceras PDF. Devuelve (semillas, informe)."""
        champions = [pid for pid, sc in dense_hits[:CH_DENSE_TOP] if sc >= CH_DENSE_MIN]
        if sparse_hits:
            champions.append(sparse_hits[0][0])
        if clause_hits:
            for pid, sc in clause_hits[:2]:
                if sc >= 0.28:
                    champions.append(pid)
        champions = list(
            dict.fromkeys(
                c for c in champions
                if c in self.passages_by_id and self._is_eligible_channel_champion(c)
            )
        )
        seeds = list(seeds)
        added, replaced = [], []
        texts = {self.passages_by_id[x].get("text_original", "").strip() for x in seeds if x in self.passages_by_id}
        for pid in champions:
            if pid in seeds or len(added) >= CH_MAX_ADD:
                continue
            txt = self.passages_by_id[pid].get("text_original", "").strip()
            if txt in texts:
                continue
            if len(seeds) >= top_k:
                victim = next((seeds[j] for j in range(len(seeds) - 1, 0, -1) if seeds[j] not in champions), None)
                if victim is None:
                    break
                seeds.remove(victim)
                replaced.append(victim)
            seeds.append(pid)
            texts.add(txt)
            added.append(pid)
        return seeds[:top_k], {"champions": champions, "added": added, "replaced": replaced}

    def retrieve_multi_event(
        self,
        base_query: str,
        sub_queries: List[str],
        top_k: int = 5,
        max_merged_evidence: int = 9,
        sub_top_k: int = 3,
        expand_graph: bool = True,
        domain_query: Optional[str] = None,
        sub_domain_queries: Optional[List[str]] = None,
        balanced_budget: bool = False,
        sub_ids: Optional[List[str]] = None,
    ) -> Dict[str, Any]:
        """Recuperacion balanceada para consultas secuenciales multi-evento.

        Ejecuta `retrieve()` sobre la consulta global y cada sub-consulta atomica, y fusiona
        los resultados mediante seleccion Round-Robin + Reciprocal Rank Fusion (RRF) deduplicada
        para garantizar cobertura normativa de todas las fases/transiciones descritas por el usuario.

        balanced_budget=True (M2, subconsultas de la descomposicion previa): sub_top_k y max_merged_evidence son el
        presupuesto de multi_event_budget(); las subconsultas se recuperan en paralelo (multi_event_workers() hilos,
        tras la consulta global, que se ejecuta antes y sola) y la seleccion es por turnos entre subconsultas con
        deduplicacion en cascada; cada pasaje lleva matched_sub_ids (sub_ids o Q1..Qn).
        """
        clean_subs = [sq.strip() for sq in (sub_queries or []) if isinstance(sq, str) and sq.strip()]
        if len(clean_subs) < 2:
            return self.retrieve(base_query, top_k=top_k, expand_graph=expand_graph, domain_query=domain_query)

        base_res = self.retrieve(base_query, top_k=top_k, expand_graph=expand_graph, domain_query=domain_query)
        # Respetar abstenciones reales fuera de dominio de la consulta global (nunca rescatar OOD)
        if base_res.get("status") == "ABSTAIN" and base_res.get("reason") == "OUT_OF_DOMAIN":
            return base_res

        def _sub_domain(idx, sub_q):
            return (
                sub_domain_queries[idx]
                if sub_domain_queries and idx < len(sub_domain_queries) and sub_domain_queries[idx]
                else (domain_query or sub_q)
            )

        if balanced_budget:
            return self._retrieve_balanced_subqueries(
                base_res, clean_subs, [_sub_domain(i, q) for i, q in enumerate(clean_subs)],
                sub_ids=sub_ids, per_sub_k=sub_top_k, total=max_merged_evidence, expand_graph=expand_graph,
                base_query=base_query)

        sub_results: List[Tuple[int, str, Dict[str, Any]]] = []
        for idx, sub_q in enumerate(clean_subs):
            sub_dom = _sub_domain(idx, sub_q)
            res = self.retrieve(sub_q, top_k=sub_top_k, expand_graph=expand_graph, domain_query=sub_dom)
            if res.get("status") == "SUCCESS" and res.get("evidence"):
                sub_results.append((idx, sub_q, res))

        if not sub_results:
            return base_res

        effective_limit = min(max_merged_evidence, max(top_k, top_k + len(sub_results)))
        k_rrf = 60.0

        # Acumular puntaje RRF global y trazabilidad de que sub-consultas recuperaron cada pasaje
        rrf_acc: Dict[str, float] = {}
        ev_by_pid: Dict[str, Dict[str, Any]] = {}
        matched_subs_by_pid: Dict[str, List[int]] = {}

        def _register_list(ev_list: List[Dict[str, Any]], weight: float, sub_idx: Optional[int]):
            for rank, ev in enumerate(ev_list, 1):
                pid = ev.get("passage_id")
                if not pid:
                    continue
                rrf_acc[pid] = rrf_acc.get(pid, 0.0) + (weight / (k_rrf + rank))
                if pid not in ev_by_pid:
                    ev_by_pid[pid] = dict(ev)
                if sub_idx is not None:
                    lst = matched_subs_by_pid.setdefault(pid, [])
                    if sub_idx not in lst:
                        lst.append(sub_idx)

        base_ev = base_res.get("evidence") or []
        _register_list(base_ev, weight=1.0, sub_idx=None)
        for sub_idx, _sub_q, res in sub_results:
            _register_list(res.get("evidence") or [], weight=1.0, sub_idx=sub_idx)

        # Seleccion balanceada Round-Robin: garantiza que cada sub-consulta aporte sus mejores pasajes
        selected_pids: List[str] = []
        seen_pids = set()
        seen_texts: List[str] = []

        def _try_add(pid: str) -> bool:
            if not pid or pid in seen_pids or pid not in ev_by_pid:
                return False
            raw_t = (ev_by_pid[pid].get("text_original") or "").strip()
            for prev_t in seen_texts:
                if raw_t == prev_t:
                    return False
                if len(raw_t) > 100 and len(prev_t) > 100:
                    shorter, longer = (raw_t, prev_t) if len(raw_t) <= len(prev_t) else (prev_t, raw_t)
                    if shorter in longer and len(shorter) / len(longer) > 0.85:
                        return False
            selected_pids.append(pid)
            seen_pids.add(pid)
            if raw_t:
                seen_texts.append(raw_t)
            return True

        max_rounds = max(sub_top_k, len(base_ev))
        for r in range(max_rounds):
            if len(selected_pids) >= effective_limit:
                break
            # Priorizar una evidencia por cada sub-consulta atomica en cada ronda
            for _sub_idx, _sub_q, res in sub_results:
                if len(selected_pids) >= effective_limit:
                    break
                evs = res.get("evidence") or []
                if r < len(evs):
                    _try_add(evs[r].get("passage_id"))
            # Intercalar evidencia de la consulta global en la misma ronda
            if len(selected_pids) < effective_limit and r < len(base_ev):
                _try_add(base_ev[r].get("passage_id"))

        # Completar plazas restantes (si las hubiera) ordenando por puntaje RRF acumulado
        if len(selected_pids) < effective_limit:
            for pid, _sc in sorted(rrf_acc.items(), key=lambda x: x[1], reverse=True):
                if len(selected_pids) >= effective_limit:
                    break
                _try_add(pid)

        merged_evidence: List[Dict[str, Any]] = []
        for pid in selected_pids:
            rec = dict(ev_by_pid[pid])
            rec["rrf_multi_event_score"] = round(rrf_acc.get(pid, 0.0), 4)
            rec["matched_subqueries"] = list(matched_subs_by_pid.get(pid, []))
            merged_evidence.append(rec)

        # Fusionar related_passages deduplicados (excluyendo los ya promovidos a evidence)
        merged_related: List[Dict[str, Any]] = []
        seen_rel = set(seen_pids)
        for src_res in [base_res, *(r for _, _, r in sub_results)]:
            for rel in src_res.get("related_passages") or []:
                rpid = rel.get("passage_id")
                if not rpid or rpid in seen_rel:
                    continue
                seen_rel.add(rpid)
                merged_related.append(dict(rel))
                if len(merged_related) >= 4:
                    break
            if len(merged_related) >= 4:
                break

        # Fusionar clause_hits por maximo score por passage_id
        merged_clause_map: Dict[str, float] = {}
        for src_res in [base_res, *(r for _, _, r in sub_results)]:
            for ch in src_res.get("clause_hits") or []:
                cpid = ch.get("passage_id")
                csc = float(ch.get("score") or 0.0)
                if cpid and csc > merged_clause_map.get(cpid, 0.0):
                    merged_clause_map[cpid] = csc
        merged_clause_hits = [
            {"passage_id": pid, "score": round(sc, 4)}
            for pid, sc in sorted(merged_clause_map.items(), key=lambda x: x[1], reverse=True)[:6]
        ]

        return {
            "status": "SUCCESS",
            "query": base_query,
            "evidence": merged_evidence,
            "related_passages": merged_related,
            "clause_hits": merged_clause_hits,
            "operating_mode": base_res.get("operating_mode", self.operating_mode),
            "degradation_reason": base_res.get("degradation_reason", self.degradation_reason),
            "source_sha256_verified": base_res.get("source_sha256_verified", self.source_sha256_verified),
            "scope_preference": base_res.get("scope_preference"),
            "channel_champions": base_res.get("channel_champions"),
            "multi_event": {
                "enabled": True,
                "sub_queries": clean_subs,
                "active_subquery_indices": [idx for idx, _, _ in sub_results],
                "subquery_hit_counts": {idx: len(res.get("evidence") or []) for idx, _, res in sub_results},
                "merged_evidence_count": len(merged_evidence),
                "effective_limit": effective_limit,
            },
        }

    def _retrieve_balanced_subqueries(self, base_res, subs, domains, sub_ids=None, per_sub_k=None, total=None,
                                      expand_graph=True, base_query=""):
        """M2: recuperacion paralela por subconsulta + seleccion por turnos con deduplicacion en cascada."""
        n = len(subs)
        ids = [str(s) for s in (sub_ids or [])]
        if len(ids) != n or len(set(ids)) != n:
            ids = [f"Q{i + 1}" for i in range(n)]
        d_k, d_total = multi_event_budget(n)
        per_sub_k = max(1, int(per_sub_k or d_k))
        total = max(1, min(MULTI_EVENT_HARD_CAP, int(total or d_total)))
        workers = min(multi_event_workers(), n)
        # M9b: consulta amplia (5+ subconsultas): mas saltos de remision en el canal Padre-Hijo.
        pc_channel = getattr(self, "parent_child", None)  # dobles de test sin __init__
        wide = pc_channel is not None and n >= PC_WIDE_MIN_SUBQUERIES
        pc_depth = PC_WIDE_REF_DEPTH if wide else None

        # M17: con diversidad de familias se piden FAMILY_LOOKAHEAD - 1 candidatos de mas por subconsulta; solo se usan
        # si aportan una familia de articulos que aun no esta en la seleccion.
        diversity = family_diversity_enabled()
        fetch_k = per_sub_k + (FAMILY_LOOKAHEAD - 1 if diversity else 0)

        def _one(i):
            try:
                return self.retrieve(subs[i], top_k=fetch_k, expand_graph=expand_graph, domain_query=domains[i],
                                     pc_ref_depth=pc_depth, pc_aux_top=PC_AUX_TOP_WIDE if wide else None)
            except Exception as exc:   # una subconsulta fallida no tumba las demas
                return {"status": "ERROR", "evidence": [], "error": str(exc)[:200]}

        if workers > 1:
            from concurrent.futures import ThreadPoolExecutor
            with ThreadPoolExecutor(max_workers=workers, thread_name_prefix="rre-sub") as pool:
                results = list(pool.map(_one, range(n)))
        else:
            results = [_one(i) for i in range(n)]

        windows = [
            [ev for ev in (res.get("evidence") or []) if isinstance(ev, dict) and ev.get("passage_id")]
            if res.get("status") == "SUCCESS" else []
            for res in results
        ]
        lists = [w[:per_sub_k] for w in windows]   # lista propia de cada subconsulta (cobertura y conteos)
        if not any(lists):
            return base_res

        dedup = _CascadeDeduplicator()
        ev_by_pid: Dict[str, Dict[str, Any]] = {}
        dropped: List[Dict[str, Any]] = []

        def _take(item, sid):
            dup, rule = dedup.duplicate_of(item)
            if dup is not None:
                if dup != item.get("passage_id"):
                    dropped.append({"passage_id": item.get("passage_id"), "duplicate_of": dup, "rule": rule,
                                    "sub_id": sid})
                return False
            dedup.add(item)
            ev_by_pid[item["passage_id"]] = dict(item)
            return True

        # Reparto por turnos: en cada ronda, el siguiente pasaje no duplicado de cada subconsulta.
        # M17: mientras una subconsulta no haya aportado una familia de articulos propia (todas sus elecciones caen en
        # familias ya seleccionadas por otras), entre sus FAMILY_LOOKAHEAD siguientes candidatos se prefiere el de una
        # familia aun no seleccionada; si no hay ninguno, el siguiente de su lista propia, como antes. Cada subconsulta
        # aporta como maximo per_sub_k pasajes; un candidato extra (fuera de su lista propia) solo entra por familia nueva.
        consumed = [set() for _ in range(n)]
        picks = [0] * n
        families: set = set()
        own_family = [False] * n

        def _next_for(i):
            pending = [j for j in range(len(windows[i])) if j not in consumed[i]]
            if diversity and not own_family[i]:
                for j in pending[:FAMILY_LOOKAHEAD]:
                    fam = article_family(windows[i][j])
                    if fam and fam not in families and dedup.duplicate_of(windows[i][j])[0] is None:
                        return j
            for j in pending:
                if j < per_sub_k:
                    return j
            return None

        while len(dedup.order) < total:
            progressed = False
            for i in range(n):
                if len(dedup.order) >= total:
                    break
                while picks[i] < per_sub_k:
                    j = _next_for(i)
                    if j is None:
                        break
                    consumed[i].add(j)
                    item = windows[i][j]
                    if _take(item, ids[i]):
                        picks[i] += 1
                        fam = article_family(item)
                        if fam and fam not in families:
                            families.add(fam)
                            own_family[i] = True
                        if j >= per_sub_k:
                            lists[i].append(item)
                        progressed = True
                        break
            if not progressed:
                break
        # Plazas sobrantes (1): nodo correlativo de cada pasaje seleccionado (remision explicita del grafo hacia el
        # apartado paralelo del articulo citado), heredando las subconsultas de su pasaje de origen.
        correlated_from: Dict[str, str] = {}
        for src_pid in list(dedup.order):
            if len(dedup.order) >= total:
                break
            for node in self._correlated_nodes(src_pid):
                if len(dedup.order) >= total:
                    break
                if _take(node, None):
                    correlated_from[node["passage_id"]] = src_pid
        # Plazas sobrantes (1b, M9b): padres remitidos (cross_references) de cada pasaje seleccionado.
        crossref_from: Dict[str, str] = {}
        if pc_channel is not None:
            for src_pid in list(dedup.order):
                if len(dedup.order) >= total:
                    break
                for target, via in pc_channel.referenced_passages(src_pid)[:PC_EXPANSION_PER_PASSAGE]:
                    if len(dedup.order) >= total:
                        break
                    node = self._passage_record(target, relation="cross_reference_parent")
                    if node is not None:
                        node["via_parent"] = via
                        if _take(node, None):
                            crossref_from[target] = src_pid
        # Plazas sobrantes (2): evidencia de la consulta global, en su orden.
        for item in base_res.get("evidence") or []:
            if len(dedup.order) >= total:
                break
            if isinstance(item, dict) and item.get("passage_id"):
                _take(item, None)

        # matched_sub_ids: subconsultas cuya lista contiene el pasaje o uno equivalente (misma cascada).
        matched: Dict[str, List[str]] = {pid: [] for pid in dedup.order}
        for i in range(n):
            for item in lists[i]:
                dup, _rule = dedup.duplicate_of(item)
                if dup is not None and ids[i] not in matched[dup]:
                    matched[dup].append(ids[i])
        for pid, src_pid in list(correlated_from.items()) + list(crossref_from.items()):
            for sid in matched.get(src_pid, []):
                if sid not in matched[pid]:
                    matched[pid].append(sid)
        merged_evidence = []
        for pid in dedup.order:
            rec = ev_by_pid[pid]
            if pid in correlated_from:
                rec["correlated_from"] = correlated_from[pid]
            if pid in crossref_from:
                rec["cross_reference_from"] = crossref_from[pid]
            rec["matched_sub_ids"] = list(matched[pid])
            rec["matched_subqueries"] = [ids.index(s) for s in matched[pid]]
            merged_evidence.append(rec)

        # Relacionados: sin repetir ningun pasaje seleccionado (misma cascada); como antes, hasta 4.
        merged_related: List[Dict[str, Any]] = []
        for src_res in [base_res, *results]:
            for rel in src_res.get("related_passages") or []:
                if len(merged_related) >= 4:
                    break
                if not isinstance(rel, dict) or not rel.get("passage_id"):
                    continue
                if dedup.duplicate_of(rel)[0] is not None:
                    continue
                if any(r["passage_id"] == rel["passage_id"] for r in merged_related):
                    continue
                merged_related.append(dict(rel))

        merged_clause_map: Dict[str, float] = {}
        for src_res in [base_res, *results]:
            for ch in src_res.get("clause_hits") or []:
                cpid = ch.get("passage_id")
                csc = float(ch.get("score") or 0.0)
                if cpid and csc > merged_clause_map.get(cpid, 0.0):
                    merged_clause_map[cpid] = csc
        merged_clause_hits = [
            {"passage_id": pid, "score": round(sc, 4)}
            for pid, sc in sorted(merged_clause_map.items(), key=lambda x: x[1], reverse=True)[:6]
        ]

        coverage = {sid: [pid for pid in dedup.order if sid in matched[pid]] for sid in ids}
        parent_child = None
        if pc_channel is not None:
            parent_child = self._parent_child_payload(merged_evidence, None)
            aux: Dict[str, Dict[str, Any]] = {}
            for res in [base_res, *results]:  # contexto de nivel 2-3 de todas las subconsultas, mejor puntuacion
                for ctx in (res.get("parent_child") or {}).get("auxiliary") or []:
                    if ctx["chunk_id"] not in aux or ctx["score"] > aux[ctx["chunk_id"]]["score"]:
                        aux[ctx["chunk_id"]] = ctx
            limit = PC_AUX_TOP_WIDE if wide else PC_AUX_TOP_MULTI
            parent_child["auxiliary"] = sorted(aux.values(), key=lambda c: (-c["score"], c["chunk_id"]))[:limit]
            for n_ref, ctx in enumerate(parent_child["auxiliary"], 1):   # M10a: referencias AUX-n del paquete final
                ctx["aux_ref"] = f"AUX-{n_ref}"
            parent_child["wide_query"] = wide
            parent_child["ref_depth"] = pc_depth or PC_REF_DEPTH
        result = {
            "status": "SUCCESS",
            "query": base_query,
            "evidence": merged_evidence,
            "related_passages": merged_related,
            "clause_hits": merged_clause_hits,
            "operating_mode": base_res.get("operating_mode", self.operating_mode),
            "degradation_reason": base_res.get("degradation_reason", self.degradation_reason),
            "source_sha256_verified": base_res.get("source_sha256_verified", self.source_sha256_verified),
            "scope_preference": base_res.get("scope_preference"),
            "channel_champions": base_res.get("channel_champions"),
            "multi_event": {
                "enabled": True,
                "mode": "balanced_budget",
                "sub_queries": list(subs),
                "sub_ids": ids,
                "active_subquery_indices": [i for i in range(n) if lists[i]],
                "subquery_hit_counts": {i: len(lists[i]) for i in range(n)},
                "subquery_errors": {ids[i]: r.get("error") for i, r in enumerate(results) if r.get("error")},
                "merged_evidence_count": len(merged_evidence),
                "effective_limit": total,
                "budget": {"n_subqueries": n, "per_sub_k": per_sub_k, "total": total,
                           "hard_cap": MULTI_EVENT_HARD_CAP, "workers": workers},
                "family_diversity": {"enabled": diversity, "lookahead": FAMILY_LOOKAHEAD if diversity else 0,
                                     "families": sorted(families)},
                "coverage": coverage,
                "uncovered_sub_ids": [sid for sid in ids if not coverage[sid]],
                "dedup_dropped": dropped[:30],
                "cross_reference_added": dict(crossref_from),
            },
        }
        if parent_child is not None:
            result["parent_child"] = parent_child
        return result

    def _passage_record(self, pid, relation="related"):
        """Registro con formato de evidencia para un pasaje SOR del corpus (None si no existe)."""
        p = self.passages_by_id.get(pid)
        if p is None:
            return None
        url = f"{p.get('source_url', '')}#page={p.get('pdf_page_index')}"
        return {"passage_id": pid, "article_id": p.get("article_id"), "page": p.get("pdf_page_index"),
                "title": p.get("heading_path", [""])[0] if p.get("heading_path") else f"Articulo {p.get('article_id')}",
                "score": 0.0, "source_url": url, "text_original": p.get("text_original", ""),
                "is_seed": False, "is_stitched": False, "relation": relation,
                "source_spans": [{"kun": pid, "page": p.get("pdf_page_index"), "url": url}]}
