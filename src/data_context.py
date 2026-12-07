"""Cargador unico compartido en memoria del corpus SOR y su grafo (capa 1: Datos y Corpus).

DataContext lee una sola vez passages_candidate.json y knowledge_graph_candidate.json y entrega a todos los
consumidores (RagEngine, ADA, RRE) las mismas referencias: pasajes, indice por id, aristas y KnowledgeGraph.

Contrato:
- Los datos son de SOLO LECTURA para los consumidores. No se copian: modificarlos afecta a todos los motores vivos.
- DataContext.get() comparte una instancia por pareja de rutas. La vuelve a cargar si cambia alguno de los archivos.
- La cache usa referencias debiles: el contexto vive mientras algun motor lo use y despues se libera.
"""

import json
import os
import sys
import threading
import weakref
from typing import Any, Dict, List, Optional, Tuple

# El proyecto importa sus modulos como 'x' y como 'src.x'. Ambos nombres deben ser el MISMO modulo: si no, habria
# dos caches y el corpus se cargaria dos veces.
sys.modules.setdefault("data_context", sys.modules[__name__])
sys.modules.setdefault("src.data_context", sys.modules[__name__])

try:
    from graph_manager import KnowledgeGraph
except ImportError:  # ejecucion como paquete src
    from src.graph_manager import KnowledgeGraph

try:
    from corpus_manifest import verify_at_startup as _verify_corpus_manifest
except ImportError:  # ejecucion como paquete src
    from src.corpus_manifest import verify_at_startup as _verify_corpus_manifest

PASSAGES_FILENAME = "passages_candidate.json"
GRAPH_FILENAME = "knowledge_graph_candidate.json"


def _normalize(path: str) -> str:
    return os.path.normcase(os.path.realpath(path))


def _signature(path: str) -> Optional[Tuple[int, int]]:
    try:
        st = os.stat(path)
    except FileNotFoundError:
        return None
    return st.st_mtime_ns, st.st_size


class DataContext:
    """Pasajes y grafo de una edicion del corpus, cargados una vez. Obtener siempre con DataContext.get()."""

    _cache: "weakref.WeakValueDictionary[Tuple[str, str], DataContext]" = weakref.WeakValueDictionary()
    _cache_lock = threading.Lock()

    def __init__(self, passages_path: str, graph_path: str):
        # Huella SHA-256 de los PDF del manifiesto: una vez por proceso (CORPUS_MANIFEST_STRICT=1 la hace bloqueante).
        _verify_corpus_manifest()
        self.passages_path = _normalize(passages_path)
        self.graph_path = _normalize(graph_path)
        # La firma se toma antes de leer: un cambio durante la lectura invalida la entrada en el siguiente get().
        self._file_signature = self._current_signature(self.passages_path, self.graph_path)

        with open(self.passages_path, "r", encoding="utf-8") as f:
            self.passages: List[Dict[str, Any]] = json.load(f)
        self.passages_by_id: Dict[str, Dict[str, Any]] = {p["passage_id"]: p for p in self.passages}

        self.graph_edges: List[Dict[str, Any]] = []
        if os.path.exists(self.graph_path):
            with open(self.graph_path, "r", encoding="utf-8") as f:
                self.graph_edges = json.load(f).get("edges", [])

        self._knowledge_graph: Optional[KnowledgeGraph] = None
        self._graph_lock = threading.Lock()

    @staticmethod
    def _current_signature(passages_path: str, graph_path: str):
        return _signature(passages_path), _signature(graph_path)

    @property
    def knowledge_graph(self) -> KnowledgeGraph:
        """KnowledgeGraph compartido; se construye en el primer acceso (RRE por si solo no lo necesita)."""
        if self._knowledge_graph is None:
            with self._graph_lock:
                if self._knowledge_graph is None:
                    kg = KnowledgeGraph()
                    kg.load_from_passages_and_edges(self.passages, self.graph_edges)
                    self._knowledge_graph = kg
        return self._knowledge_graph

    def matches(self, passages_path: str, graph_path: str) -> bool:
        """True si este contexto procede de esas rutas."""
        return (self.passages_path, self.graph_path) == (_normalize(passages_path), _normalize(graph_path))

    @classmethod
    def get(cls, passages_path: str, graph_path: str) -> "DataContext":
        """Instancia compartida para esas rutas; la crea o la renueva si los archivos cambiaron en disco."""
        key = (_normalize(passages_path), _normalize(graph_path))
        with cls._cache_lock:
            ctx = cls._cache.get(key)
            if ctx is None or ctx._file_signature != cls._current_signature(*key):
                ctx = cls(*key)
                cls._cache[key] = ctx
            return ctx

    @classmethod
    def resolve(cls, passages_path: str, graph_path: str, data_context: Optional["DataContext"] = None) -> "DataContext":
        """Devuelve data_context si se indica (exige las mismas rutas) o la instancia compartida."""
        if data_context is None:
            return cls.get(passages_path, graph_path)
        if not data_context.matches(passages_path, graph_path):
            raise ValueError(
                f"DataContext incompatible: procede de {data_context.passages_path} y {data_context.graph_path}, "
                f"pero se esperaba {_normalize(passages_path)} y {_normalize(graph_path)}"
            )
        return data_context

    @classmethod
    def for_base_dir(cls, base_dir: str) -> "DataContext":
        """Instancia compartida del corpus situado en base_dir."""
        return cls.get(os.path.join(base_dir, PASSAGES_FILENAME), os.path.join(base_dir, GRAPH_FILENAME))

    @classmethod
    def clear_cache(cls) -> None:
        """Vacia la cache (pruebas). Los motores ya creados conservan su contexto."""
        with cls._cache_lock:
            cls._cache.clear()
