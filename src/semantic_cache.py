"""M11d - Cache semantica de respuestas certificadas (capa de sintesis; ADA_SEMANTIC_CACHE=1).

Una consulta casi identica a otra ya respondida (coseno >= SEMANTIC_CACHE_MIN_COS entre sus vectores
all-MiniLM-L6-v2, el modelo denso que el RRE ya tiene en memoria) reutiliza la respuesta sin llamar al LLM.

Solo se guardan respuestas CERTIFICADAS: estado SUCCESS y decision del DIG/V4 = PERMITIR. Guardas deterministas
para no confundir consultas parecidas con respuesta normativa distinta:
- mismo idioma de presentacion y mismo top_k;
- mismas cifras (pesos, edades, tiempos, categorias como U18 o -66 kg);
- mismas marcas de negacion (no, sin, nunca, not, without...).
Memoria del proceso (LRU de SEMANTIC_CACHE_MAX entradas), ligada a la edicion del corpus: un reinicio o una edicion
nueva la vacian. Sin modelo denso la cache queda inactiva.
"""
import copy
import os
import re
import threading
import unicodedata
from collections import OrderedDict

SEMANTIC_CACHE_MIN_COS = float(os.environ.get("SEMANTIC_CACHE_MIN_COS", "0.94"))
SEMANTIC_CACHE_MAX = int(os.environ.get("SEMANTIC_CACHE_MAX", "256"))
_NUMBER = re.compile(r"\d+(?:[.,]\d+)?")
_WORD = re.compile(r"[a-z]+")
NEGATIONS = frozenset({"no", "ni", "sin", "nunca", "jamas", "tampoco", "not", "without", "never", "nor",
                       "cannot", "cant", "dont", "doesnt", "isnt"})


def enabled():
    return os.environ.get("ADA_SEMANTIC_CACHE", "").strip() == "1"


def _fold(text):
    return "".join(c for c in unicodedata.normalize("NFD", (text or "").lower()) if unicodedata.category(c) != "Mn")


def guard_key(query):
    """Elementos que deben coincidir literalmente: cifras y negaciones."""
    folded = _fold(query).replace("'", "")
    nums = frozenset(n.replace(",", ".") for n in _NUMBER.findall(folded))
    negs = frozenset(w for w in _WORD.findall(folded) if w in NEGATIONS)
    return nums, negs


def certified(result):
    """Respuesta reutilizable: SUCCESS y decision de integridad PERMITIR."""
    if not isinstance(result, dict) or result.get("status") != "SUCCESS":
        return False
    return (result.get("decision_integrity") or {}).get("decision") == "PERMITIR"


class SemanticCache:
    def __init__(self, encode, corpus_version="", min_cos=None, max_items=None):
        """encode(text) -> vector normalizado (numpy) o None."""
        self._encode = encode
        self.corpus_version = corpus_version
        self.min_cos = SEMANTIC_CACHE_MIN_COS if min_cos is None else min_cos
        self.max_items = SEMANTIC_CACHE_MAX if max_items is None else max_items
        self._items = OrderedDict()
        self._lock = threading.Lock()

    def _vector(self, query):
        try:
            vec = self._encode(query)
        except Exception:
            return None
        return vec

    def lookup(self, query, language=None, top_k=5):
        """(resultado copiado, info) del mejor acierto, o (None, None)."""
        if not self._items:
            return None, None
        vec = self._vector(query)
        if vec is None:
            return None, None
        guard = guard_key(query)
        best, best_cos = None, -1.0
        with self._lock:
            for key, item in self._items.items():
                if (item["language"], item["top_k"], item["guard"], item["corpus"]) != \
                        (language, top_k, guard, self.corpus_version):
                    continue
                cos = float((item["vector"] * vec).sum())
                if cos >= self.min_cos and cos > best_cos:
                    best, best_cos = key, cos
            if best is None:
                return None, None
            self._items.move_to_end(best)
            item = self._items[best]
            return copy.deepcopy(item["result"]), {"hit": True, "similarity": round(best_cos, 4),
                                                   "source_query": item["query"]}

    def store(self, query, result, language=None, top_k=5):
        """Guarda la respuesta si esta certificada. Devuelve True si se guardo."""
        if not certified(result):
            return False
        vec = self._vector(query)
        if vec is None:
            return False
        with self._lock:
            self._items[(query, language, top_k)] = {
                "query": query, "language": language, "top_k": top_k, "guard": guard_key(query),
                "corpus": self.corpus_version, "vector": vec, "result": copy.deepcopy(result)}
            self._items.move_to_end((query, language, top_k))
            while len(self._items) > self.max_items:
                self._items.popitem(last=False)
        return True

    def __len__(self):
        return len(self._items)
