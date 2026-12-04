"""
LLM Provider Abstraction Layer for IJF-SOR-Assistant
====================================================
Provides a unified interface for Gemini and Groq with automatic fallback,
error classification, retry handling, and credential safety.
"""

import os
import json
import urllib.request
import urllib.error
import time
from typing import Callable, Dict, Any, Optional, Tuple

def _load_env_fallback():
    """Safely populates environment variables from .env if present and not already set in os.environ."""
    candidates = [
        os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), ".env"),
        os.path.join(os.getcwd(), ".env")
    ]
    for env_path in candidates:
        if os.path.exists(env_path):
            try:
                with open(env_path, "r", encoding="utf-8") as f:
                    for line in f:
                        line = line.strip()
                        if line and not line.startswith("#") and "=" in line:
                            k, v = line.split("=", 1)
                            k = k.strip()
                            v = v.strip().strip("'\"")
                            if k and k not in os.environ:
                                os.environ[k] = v
                break
            except Exception:
                pass

_load_env_fallback()

# Esquema de la respuesta de analisis de ADA (subconjunto OpenAPI que acepta Gemini). Solo FORMATO:
# el contenido lo sigue evaluando el DIG.
_STR = {"type": "STRING"}
# Orden de generacion (F2): primero lo que exige la verificacion (citas literales, suficiencia, identificadores) y el
# dictamen; la prosa larga ('extended_analysis') al final, para que un corte por limite de tokens no se lleve los campos
# que decide el DIG. Gemini respeta 'propertyOrdering'; las claves y su obligatoriedad no cambian.
ANALYSIS_PROPERTY_ORDER = ["evidence_quotes", "answerability", "citations", "summary", "normative_basis",
                           "conditions_and_exceptions", "limitations", "evidence_conflicts", "extended_analysis"]
ANALYSIS_RESPONSE_SCHEMA = {
    "type": "OBJECT",
    "properties": {
        "summary": _STR, "normative_basis": _STR,
        "citations": {"type": "ARRAY", "items": _STR},
        "conditions_and_exceptions": _STR, "extended_analysis": _STR, "limitations": _STR,
        "answerability": _STR,
        "evidence_quotes": {"type": "ARRAY", "items": {
            "type": "OBJECT",
            "properties": {"passage_id": _STR, "quote": _STR, "supports": _STR},
            "required": ["passage_id", "quote", "supports"],
            "propertyOrdering": ["passage_id", "quote", "supports"]}},
        "evidence_conflicts": {"type": "ARRAY", "items": _STR},
    },
    "required": ["summary", "normative_basis", "citations", "conditions_and_exceptions", "extended_analysis",
                 "limitations", "answerability", "evidence_quotes", "evidence_conflicts"],
    "propertyOrdering": ANALYSIS_PROPERTY_ORDER,
}

# Esquema de la descomposicion previa de la consulta (M1, ADA_QUERY_DECOMPOSITION=1): subconsultas atomicas con su
# formulacion en espanol y en ingles tecnico. Solo FORMATO: query_decomposition valida el contenido (duplicados,
# localizadores inventados, dependencias, tope de subconsultas). Los topes de cantidad no se envian al proveedor.
_ENUM_KIND = {"type": "STRING", "format": "enum", "enum": ["explicit", "implicit"]}
QUERY_DECOMPOSITION_SCHEMA = {
    "type": "OBJECT",
    "properties": {
        "sub_queries": {"type": "ARRAY", "items": {
            "type": "OBJECT",
            "properties": {"id": _STR, "kind": _ENUM_KIND, "depends_on": _STR, "source_span": _STR,
                           "question_es": _STR, "technical_en": _STR},
            "required": ["id", "kind", "question_es", "technical_en"],
            "propertyOrdering": ["id", "kind", "depends_on", "source_span", "question_es", "technical_en"]}},
        "is_compound": {"type": "BOOLEAN"},
        "search_query_en": _STR,
    },
    "required": ["sub_queries", "is_compound", "search_query_en"],
    "propertyOrdering": ["sub_queries", "is_compound", "search_query_en"],
}


# M3 (subconsultas de la descomposicion): el mismo esquema del analisis con 'sub_answers' OBLIGATORIO, una entrada por
# subconsulta (id, veredicto y respuesta directa). Va despues de las citas y antes del 'summary' (veredicto unificado).
SUB_ANSWER_VERDICTS = ("SI", "NO", "CONDICIONAL", "SIN_RESPALDO")
_SUB_ANSWER_ITEM = {
    "type": "OBJECT",
    "properties": {"id": _STR, "verdict": {"type": "STRING", "format": "enum", "enum": list(SUB_ANSWER_VERDICTS)},
                   "answer": _STR},
    "required": ["id", "verdict", "answer"],
    "propertyOrdering": ["id", "verdict", "answer"],
}
ANALYSIS_SUB_ANSWERS_PROPERTY_ORDER = ["evidence_quotes", "answerability", "citations", "sub_answers", "summary",
                                       "normative_basis", "conditions_and_exceptions", "limitations",
                                       "evidence_conflicts", "extended_analysis"]
ANALYSIS_SUB_ANSWERS_SCHEMA = {
    "type": "OBJECT",
    "properties": dict(ANALYSIS_RESPONSE_SCHEMA["properties"],
                       sub_answers={"type": "ARRAY", "items": _SUB_ANSWER_ITEM}),
    "required": list(ANALYSIS_RESPONSE_SCHEMA["required"]) + ["sub_answers"],
    "propertyOrdering": ANALYSIS_SUB_ANSWERS_PROPERTY_ORDER,
}


def _response_schema(json_schema):
    """json_schema=True -> esquema del analisis de ADA (comportamiento anterior); un dict -> ese esquema."""
    return json_schema if isinstance(json_schema, dict) else ANALYSIS_RESPONSE_SCHEMA

# Presupuesto de salida y plazos (F2). Valores por defecto = comportamiento anterior; se ajustan por entorno.
#   LLM_MAX_OUTPUT_TOKENS        tope de salida de Gemini (incluye el razonamiento en modelos que razonan)
#   LLM_MAX_OUTPUT_TOKENS_GROQ   tope de salida de Groq (por defecto, el mismo que Gemini)
#   LLM_THINKING_BUDGET          presupuesto de razonamiento de Gemini (thinkingConfig.thinkingBudget); sin valor
#                                no se envia y decide el modelo
#   LLM_TIMEOUT_GEMINI_SECS / LLM_TIMEOUT_GROQ_SECS   plazo de cada llamada HTTP
DEFAULT_MAX_OUTPUT_TOKENS = 4096
DEFAULT_TIMEOUT_GEMINI_SECS = 35
DEFAULT_TIMEOUT_GROQ_SECS = 30


def _env_int(name: str, default: Optional[int], minimum: int = 0) -> Optional[int]:
    """Entero de una variable de entorno; vacia, no numerica o menor que 'minimum' -> 'default'."""
    raw = os.environ.get(name, "").strip()
    if not raw:
        return default
    try:
        val = int(raw)
    except ValueError:
        return default
    return val if val >= minimum else default


env_int = _env_int   # uso publico (p. ej. presupuesto del verificador V4 en ada_assistant)


def max_output_tokens(provider: str = "Gemini") -> int:
    base = _env_int("LLM_MAX_OUTPUT_TOKENS", DEFAULT_MAX_OUTPUT_TOKENS, minimum=1)
    if provider == "Groq":
        return _env_int("LLM_MAX_OUTPUT_TOKENS_GROQ", base, minimum=1)
    return base


def thinking_budget() -> Optional[int]:
    return _env_int("LLM_THINKING_BUDGET", None, minimum=0)


def request_timeout(provider: str = "Gemini") -> int:
    if provider == "Groq":
        return _env_int("LLM_TIMEOUT_GROQ_SECS", DEFAULT_TIMEOUT_GROQ_SECS, minimum=1)
    return _env_int("LLM_TIMEOUT_GEMINI_SECS", DEFAULT_TIMEOUT_GEMINI_SECS, minimum=1)


# Plazo global de la fase de analisis de UNA consulta (F3): cascada de modelos + reintento. LLM_QUERY_BUDGET_SECS=0
# lo desactiva (comportamiento anterior: cada llamada solo con su propio timeout).
DEFAULT_QUERY_BUDGET_SECS = 90
MIN_CALL_SECS = 5   # no se inicia una llamada con menos tiempo restante que esto


def query_budget_secs() -> Optional[int]:
    raw = os.environ.get("LLM_QUERY_BUDGET_SECS", "").strip()
    if raw == "0":
        return None
    return _env_int("LLM_QUERY_BUDGET_SECS", DEFAULT_QUERY_BUDGET_SECS, minimum=1)


def remaining_secs(deadline: Optional[float]) -> Optional[float]:
    return None if deadline is None else deadline - time.time()


# Motivos de fin que indican salida cortada por el limite de tokens (Gemini: MAX_TOKENS; Groq/OpenAI: length).
TRUNCATION_FINISH_REASONS = frozenset({"MAX_TOKENS", "LENGTH"})


def is_truncated(finish_reason: Optional[str]) -> bool:
    """True si el proveedor declaro que la salida se corto por el limite de tokens de salida."""
    return str(finish_reason or "").strip().upper() in TRUNCATION_FINISH_REASONS


class LLMProviderError(Exception):
    """Base exception for LLM provider errors."""
    def __init__(self, message: str, error_type: str, retry_after: Optional[int] = None, status_code: Optional[int] = None,
                 is_timeout: bool = False):
        super().__init__(message)
        self.is_timeout = is_timeout  # N1 (F4a): timeout de conexion o de lectura (error_type sigue siendo TEMPORARY)
        self.error_type = error_type  # 'QUOTA', 'AUTH', 'NOT_FOUND', 'TEMPORARY', 'CONTENT', 'CONFIG', 'DEADLINE'
        self.retry_after = retry_after
        self.status_code = status_code


# Espera exponencial ante HTTP 503 (sobrecarga temporal): se reintenta el MISMO modelo antes de pasar al siguiente
# modelo o proveedor. LLM_503_BACKOFF="2,4" (segundos por reintento); "0" lo desactiva.
DEFAULT_503_BACKOFF = (2.0, 4.0)
_sleep = time.sleep


def backoff_503_delays() -> Tuple[float, ...]:
    raw = os.environ.get("LLM_503_BACKOFF", "").strip()
    if not raw:
        return DEFAULT_503_BACKOFF
    try:
        delays = tuple(float(x) for x in raw.split(",") if x.strip())
    except ValueError:
        return DEFAULT_503_BACKOFF
    return tuple(d for d in delays if d > 0)


def call_with_503_backoff(fn: Callable[[], Any], deadline: Optional[float] = None,
                          on_retry: Optional[Callable[[int, float], None]] = None) -> Any:
    """Ejecuta fn(); ante LLMProviderError 503 espera 2 s, 4 s... y lo reintenta. Otros errores, reintentos agotados o
    falta de plazo para esperar y lanzar otra llamada (MIN_CALL_SECS) propagan el error para que actue la cascada."""
    delays = backoff_503_delays()
    attempt = 0
    while True:
        try:
            return fn()
        except LLMProviderError as e:
            if e.status_code != 503 or attempt >= len(delays):
                raise
            wait = delays[attempt]
            left = remaining_secs(deadline)
            if left is not None and left < wait + MIN_CALL_SECS:
                raise
            attempt += 1
            if on_retry:
                on_retry(attempt, wait)
            _sleep(wait)


class BaseLLMClient:
    """Abstract base class for LLM API providers."""
    def __init__(self, api_key: Optional[str] = None, model: Optional[str] = None):
        self.api_key = api_key
        self.model = model
        self.last_usage: Dict[str, int] = {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}
        self.last_finish_reason: str = "UNKNOWN"
        self.last_model_version: Optional[str] = None

    def generate(self, prompt: str, system_prompt: Optional[str] = None, json_mode: bool = False,
                 json_schema: Any = False) -> str:
        raise NotImplementedError


class GeminiClient(BaseLLMClient):
    """Native zero-dependency HTTP client for Google Gemini API."""
    DEFAULT_MODEL = "gemini-flash-lite-latest"
    _UNSET = object()

    def __init__(self, api_key: Any = _UNSET, model: Optional[str] = None):
        key = (os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY")) if api_key is self._UNSET else api_key
        if key and isinstance(key, str):
            key = key.strip().strip("'\"")
        mod = model or os.environ.get("GEMINI_MODEL") or self.DEFAULT_MODEL
        super().__init__(api_key=key, model=mod)

    def generate(self, prompt: str, system_prompt: Optional[str] = None, json_mode: bool = False,
                 json_schema: Any = False, timeout: Optional[float] = None,
                 max_output_tokens_override: Optional[int] = None,
                 thinking_budget_override: Optional[int] = None) -> str:
        """*_override (F4a): presupuesto propio de una llamada concreta (p. ej. el verificador V4); sin ellos se usan
        LLM_MAX_OUTPUT_TOKENS / LLM_THINKING_BUDGET."""
        if not self.api_key:
            raise LLMProviderError("Clave GEMINI_API_KEY ausente o no configurada.", error_type="AUTH")

        self.last_model_version = None
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{self.model}:generateContent?key={self.api_key}"
        
        full_text = prompt
        if system_prompt:
            full_text = f"{system_prompt}\n\n{prompt}"

        payload = {
            "contents": [{
                "parts": [{"text": full_text}]
            }],
            "generationConfig": {
                "temperature": 0.1,
                "topP": 0.95,
                "maxOutputTokens": max_output_tokens_override or max_output_tokens("Gemini")
            }
        }
        budget = thinking_budget_override if thinking_budget_override is not None else thinking_budget()
        if budget is not None:
            payload["generationConfig"]["thinkingConfig"] = {"thinkingBudget": budget}
        if json_mode:
            # Salida JSON garantizada por el proveedor (LLM_JSON_MODE=1, solo llamadas de analisis).
            payload["generationConfig"]["responseMimeType"] = "application/json"
            if json_schema:
                # Esquema estructurado obligatorio (LLM_JSON_SCHEMA=1): mismas claves que el contrato de ADA, o el
                # esquema propio de la llamada (p. ej. la descomposicion de la consulta).
                payload["generationConfig"]["responseSchema"] = _response_schema(json_schema)
        headers = {"Content-Type": "application/json"}

        try:
            req = urllib.request.Request(url, data=json.dumps(payload).encode('utf-8'), headers=headers, method='POST')
            with urllib.request.urlopen(req, timeout=timeout or request_timeout("Gemini")) as response:
                res_data = json.loads(response.read().decode('utf-8'))
                
                # Extract token usage metadata from Gemini response
                usage_meta = res_data.get('usageMetadata', {})
                p_tok = int(usage_meta.get('promptTokenCount', 0))
                c_tok = int(usage_meta.get('candidatesTokenCount', 0))
                t_tok = int(usage_meta.get('totalTokenCount', 0))
                if t_tok == 0 and (p_tok > 0 or c_tok > 0):
                    t_tok = p_tok + c_tok
                self.last_usage = {
                    "prompt_tokens": p_tok,
                    "completion_tokens": c_tok,
                    "total_tokens": t_tok,
                    # Tokens de razonamiento: Google los factura como salida (no estan en candidatesTokenCount).
                    "thoughts_tokens": int(usage_meta.get('thoughtsTokenCount', 0) or 0),
                    "cached_tokens": int(usage_meta.get('cachedContentTokenCount', 0) or 0),
                }
                # Version concreta que respondio (el alias '...-latest' puede apuntar a versiones distintas).
                self.last_model_version = res_data.get('modelVersion')

                candidates = res_data.get('candidates', [])
                if candidates:
                    cand = candidates[0]
                    self.last_finish_reason = cand.get('finishReason', 'STOP')
                    parts = cand.get('content', {}).get('parts', [])
                    if parts:
                        return parts[0].get('text', '')
                raise LLMProviderError("Respuesta de Gemini sin contenido válido.", error_type="CONTENT")
        except urllib.error.HTTPError as e:
            code = e.code
            try:
                body = e.read().decode('utf-8')
                data = json.loads(body)
                msg = data.get("error", {}).get("message", str(e))
            except Exception:
                msg = str(e)

            retry_after = None
            if code == 429:
                # Try extracting retry delay
                err_type = "QUOTA"
                if "retryDelay" in msg:
                    # extract rough seconds if string like '35731s'
                    import re
                    m = re.search(r'(\d+)s', msg)
                    if m:
                        retry_after = int(m.group(1))
            elif code in (401, 403):
                err_type = "AUTH"
            elif code == 404:
                err_type = "NOT_FOUND"
            elif code in (500, 502, 503, 504):
                err_type = "TEMPORARY"
            else:
                err_type = "CONTENT"

            # Ensure API key is NEVER exposed in the exception
            if self.api_key and self.api_key in msg:
                msg = msg.replace(self.api_key, "[REDACTED_API_KEY]")

            raise LLMProviderError(f"Error Gemini HTTP {code}: {msg}", error_type=err_type, retry_after=retry_after, status_code=code)
        except urllib.error.URLError as e:
            if isinstance(e.reason, TimeoutError):
                raise LLMProviderError(f"Tiempo de espera agotado con Gemini: {e.reason}", error_type="TEMPORARY", is_timeout=True)
            raise LLMProviderError(f"Error de conexión con Gemini: {e.reason}", error_type="TEMPORARY")
        except TimeoutError as e:
            # N1: un timeout durante la lectura de la respuesta no es URLError; antes caia en CONTENT.
            raise LLMProviderError(f"Tiempo de espera agotado con Gemini: {e}", error_type="TEMPORARY", is_timeout=True)
        except Exception as e:
            raise LLMProviderError(f"Fallo inesperado de Gemini: {e}", error_type="CONTENT")


class GroqClient(BaseLLMClient):
    """Native zero-dependency HTTP client for Groq Cloud API (OpenAI Chat Completion compatible)."""
    DEFAULT_MODEL = "openai/gpt-oss-120b"
    DEFAULT_USER_AGENT = "IJF-SOR-Assistant/2.0 (Windows NT 10.0; Win64; x64) Chrome/120.0.0.0 Safari/537.36"
    _UNSET = object()

    def __init__(self, api_key: Any = _UNSET, model: Optional[str] = None):
        key = os.environ.get("GROQ_API_KEY") if api_key is self._UNSET else api_key
        if key and isinstance(key, str):
            key = key.strip().strip("'\"")
        mod = model or os.environ.get("GROQ_MODEL") or self.DEFAULT_MODEL
        super().__init__(api_key=key, model=mod)

    def generate(self, prompt: str, system_prompt: Optional[str] = None, json_mode: bool = False,
                 json_schema: Any = False, timeout: Optional[float] = None) -> str:
        if not self.api_key:
            raise LLMProviderError("Clave GROQ_API_KEY ausente o no configurada.", error_type="AUTH")

        self.last_model_version = None
        url = "https://api.groq.com/openai/v1/chat/completions"
        
        messages = []
        if system_prompt:
            messages.append({"role": "system", "content": system_prompt})
        messages.append({"role": "user", "content": prompt})

        payload = {
            "model": self.model,
            "messages": messages,
            "temperature": 0.1,
            "max_tokens": max_output_tokens("Groq")
        }
        if json_mode:
            payload["response_format"] = {"type": "json_object"}
        headers = {
            "Content-Type": "application/json",
            "Authorization": f"Bearer {self.api_key}",
            "User-Agent": self.DEFAULT_USER_AGENT
        }

        try:
            req = urllib.request.Request(url, data=json.dumps(payload).encode('utf-8'), headers=headers, method='POST')
            with urllib.request.urlopen(req, timeout=timeout or request_timeout("Groq")) as response:
                res_data = json.loads(response.read().decode('utf-8'))

                # Extract token usage metadata from Groq response
                self.last_model_version = res_data.get('model')
                usage_meta = res_data.get('usage', {})
                p_tok = int(usage_meta.get('prompt_tokens', 0))
                c_tok = int(usage_meta.get('completion_tokens', 0))
                t_tok = int(usage_meta.get('total_tokens', 0))
                if t_tok == 0 and (p_tok > 0 or c_tok > 0):
                    t_tok = p_tok + c_tok
                self.last_usage = {
                    "prompt_tokens": p_tok,
                    "completion_tokens": c_tok,
                    "total_tokens": t_tok
                }

                choices = res_data.get('choices', [])
                if choices:
                    choice = choices[0]
                    self.last_finish_reason = choice.get('finish_reason', 'stop')
                    return choice.get('message', {}).get('content', '')
                raise LLMProviderError("Respuesta de Groq sin choices válidos.", error_type="CONTENT")
        except urllib.error.HTTPError as e:
            code = e.code
            try:
                body = e.read().decode('utf-8')
                data = json.loads(body)
                msg = data.get("error", {}).get("message", str(e))
            except Exception:
                msg = str(e)

            retry_after = None
            if "retry-after" in e.headers:
                try:
                    retry_after = int(e.headers.get("retry-after"))
                except Exception:
                    pass

            if code == 429:
                err_type = "QUOTA"
            elif code == 413:
                err_type = "REQUEST_TOO_LARGE"
            elif code in (401, 403):
                err_type = "AUTH"
            elif code == 404:
                err_type = "NOT_FOUND"
            elif code in (500, 502, 503, 504):
                err_type = "TEMPORARY"
            else:
                err_type = "CONTENT"

            if self.api_key and self.api_key in msg:
                msg = msg.replace(self.api_key, "[REDACTED_API_KEY]")

            raise LLMProviderError(f"Error Groq HTTP {code}: {msg}", error_type=err_type, retry_after=retry_after, status_code=code)
        except urllib.error.URLError as e:
            if isinstance(e.reason, TimeoutError):
                raise LLMProviderError(f"Tiempo de espera agotado con Groq: {e.reason}", error_type="TEMPORARY", is_timeout=True)
            raise LLMProviderError(f"Error de conexión con Groq: {e.reason}", error_type="TEMPORARY")
        except TimeoutError as e:
            raise LLMProviderError(f"Tiempo de espera agotado con Groq: {e}", error_type="TEMPORARY", is_timeout=True)
        except Exception as e:
            raise LLMProviderError(f"Fallo inesperado de Groq: {e}", error_type="CONTENT")


class MultiProviderLLMManager:
    """
    Manages multi-provider LLM invocations with automatic or manual fallback policies,
    error tracking, and session resilience.
    """
    SUPPORTED_PROVIDERS = {
        "Gemini": {
            # Solo alias y modelos vigentes para claves nuevas (2026-12): 2.5-flash y la familia 1.5 se retiraron.
            "models": ["gemini-flash-lite-latest", "gemini-flash-latest", "gemini-3.5-flash-lite", "gemini-4-hydrogen",
                       "gemini-3.5-flash"],
            "client_class": GeminiClient,
            "env_key": "GEMINI_API_KEY",
            "env_model": "GEMINI_MODEL"
        },
        "Groq": {
            "models": ["openai/gpt-oss-120b", "openai/gpt-oss-20b", "qwen/qwen3.8-27b", "allam-2-7b"],
            "client_class": GroqClient,
            "env_key": "GROQ_API_KEY",
            "env_model": "GROQ_MODEL"
        }
    }

    _UNSET = object()
    
    def __init__(
        self,
        primary_provider: Optional[str] = None,
        fallback_policy: str = "automatic",
        gemini_api_key: Any = _UNSET,
        groq_api_key: Any = _UNSET,
        gemini_model: Optional[str] = None,
        groq_model: Optional[str] = None
    ):
        # Determine primary provider: argument > env > default
        env_prov = os.environ.get("LLM_PROVIDER", "").capitalize()
        if primary_provider:
            self.primary_provider = primary_provider.capitalize()
        elif env_prov in self.SUPPORTED_PROVIDERS:
            self.primary_provider = env_prov
        else:
            self.primary_provider = "Gemini"

        self.fallback_policy = fallback_policy.lower()  # 'automatic' or 'manual'
        self.gemini_api_key = (os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY")) if gemini_api_key is self._UNSET else gemini_api_key
        if self.gemini_api_key and isinstance(self.gemini_api_key, str):
            self.gemini_api_key = self.gemini_api_key.strip().strip("'\"")

        self.groq_api_key = os.environ.get("GROQ_API_KEY") if groq_api_key is self._UNSET else groq_api_key
        if self.groq_api_key and isinstance(self.groq_api_key, str):
            self.groq_api_key = self.groq_api_key.strip().strip("'\"")
        
        # Configure models with automatic fallback to supported default if deprecated model string provided
        g_cand = gemini_model or os.environ.get("GEMINI_MODEL")
        if g_cand and g_cand in self.SUPPORTED_PROVIDERS["Gemini"]["models"]:
            self.gemini_model = g_cand
        else:
            self.gemini_model = GeminiClient.DEFAULT_MODEL

        q_cand = groq_model or os.environ.get("GROQ_MODEL")
        if q_cand and q_cand in self.SUPPORTED_PROVIDERS["Groq"]["models"]:
            self.groq_model = q_cand
        else:
            self.groq_model = GroqClient.DEFAULT_MODEL

    def get_provider_status(self) -> Dict[str, Any]:
        """Returns safe inspection info without revealing secrets."""
        def mask(key: Optional[str]) -> str:
            if not key:
                return "No configurada"
            return key[:4] + "..." + key[-3:] if len(key) >= 10 else "Configurada"

        return {
            "primary_provider": self.primary_provider,
            "fallback_policy": self.fallback_policy,
            "providers": {
                "Gemini": {
                    "available": bool(self.gemini_api_key),
                    "masked_key": mask(self.gemini_api_key),
                    "model": self.gemini_model,
                },
                "Groq": {
                    "available": bool(self.groq_api_key),
                    "masked_key": mask(self.groq_api_key),
                    "model": self.groq_model,
                }
            }
        }

    def _get_client(self, provider_name: str, gemini_model: Optional[str] = None) -> BaseLLMClient:
        prov = provider_name.capitalize()
        if prov == "Groq":
            return GroqClient(api_key=self.groq_api_key, model=self.groq_model)
        elif prov == "Gemini":
            return GeminiClient(api_key=self.gemini_api_key, model=gemini_model or self.gemini_model)
        else:
            raise ValueError(f"Proveedor desconocido: '{provider_name}'")

    def generate_with_fallback(
        self,
        prompt: str,
        system_prompt: Optional[str] = None,
        json_mode: bool = False,
        json_schema: Any = False,
        deadline: Optional[float] = None,
        gemini_model: Optional[str] = None,
        fallback_policy: Optional[str] = None
    ) -> Tuple[Optional[str], Dict[str, Any]]:
        """
        Executes generation following the configured provider and fallback policy.
        deadline (F3, epoch en segundos, opcional): ninguna llamada se inicia con menos de MIN_CALL_SECS restantes y
        el timeout de cada llamada se recorta al tiempo restante. Sin deadline, comportamiento anterior.
        gemini_model / fallback_policy (F6, opcionales): modelo Gemini y politica de fallback SOLO para esta llamada.
        El gestor es compartido entre consultas concurrentes, asi que nunca se muta su configuracion por llamada.
        Returns:
            Tuple of (generated_text, execution_metadata)
        """
        policy = fallback_policy or self.fallback_policy
        meta = {
            "primary_provider": self.primary_provider,
            "fallback_policy": policy,
            "attempted_providers": [],
            "successful_provider": None,
            "successful_model": None,
            "fallback_triggered": False,
            "fallback_reason": None,
            "token_usage": {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0},
            "errors": {},
            # Diagnostico por llamada (F1): proveedor, modelo, segundos, finish_reason y tipo de error.
            "calls": [],
            "truncated": False,
        }

        # Candidate order
        candidates = [self.primary_provider]
        alternate = "Groq" if self.primary_provider == "Gemini" else "Gemini"
        if policy == "automatic":
            candidates.append(alternate)

        for i, prov in enumerate(candidates):
            meta["attempted_providers"].append(prov)
            client = self._get_client(prov, gemini_model=gemini_model)

            # Check key availability beforehand
            if not client.api_key:
                err_msg = f"Clave de API ausente para {prov}."
                meta["errors"][prov] = {"error_type": "AUTH", "message": err_msg}
                if i == 0 and policy == "automatic":
                    meta["fallback_attempted"] = True
                    meta["fallback_reason"] = f"Clave ausente en {prov}"
                    continue
                else:
                    break

            t0 = time.time()
            call = {"provider": prov, "model": client.model}
            meta["calls"].append(call)
            if deadline is not None and remaining_secs(deadline) < MIN_CALL_SECS:
                call.update(secs=0.0, error_type="DEADLINE")
                meta["errors"][prov] = {"error_type": "DEADLINE", "message": "plazo global de la consulta agotado",
                                        "status_code": None, "retry_after": None}
                meta["deadline_exhausted"] = True
                break

            def _once(client=client, prov=prov):
                # El timeout se recalcula en cada intento: la espera por 503 consume plazo.
                timeout_kw = ({} if deadline is None
                              else {"timeout": min(float(request_timeout(prov)), remaining_secs(deadline))})
                if json_mode:
                    return client.generate(prompt=prompt, system_prompt=system_prompt, json_mode=True,
                                           **({"json_schema": json_schema} if json_schema else {}), **timeout_kw)
                return client.generate(prompt=prompt, system_prompt=system_prompt, **timeout_kw)

            try:
                text = call_with_503_backoff(_once, deadline,
                                             on_retry=lambda n, _w, call=call: call.update(retries_503=n))
                call["secs"] = round(time.time() - t0, 2)
                call["finish_reason"] = getattr(client, "last_finish_reason", "STOP")
                call["truncated"] = is_truncated(call["finish_reason"])
                call["thoughts_tokens"] = int((getattr(client, "last_usage", {}) or {}).get("thoughts_tokens", 0) or 0)
                if text:
                    meta["successful_provider"] = prov
                    meta["successful_model"] = client.model
                    meta["model_version"] = getattr(client, "last_model_version", None)
                    meta["finish_reason"] = call["finish_reason"]
                    meta["truncated"] = call["truncated"]
                    meta["token_usage"] = getattr(client, "last_usage", {
                        "prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0
                    })
                    if i > 0:
                        meta["fallback_triggered"] = True
                    return text, meta
            except LLMProviderError as e:
                call["secs"] = round(time.time() - t0, 2)
                call["error_type"] = e.error_type
                if getattr(e, "is_timeout", False):
                    call["timeout"] = True
                meta["errors"][prov] = {
                    "error_type": e.error_type,
                    "message": str(e),
                    "status_code": e.status_code,
                    "retry_after": e.retry_after
                }

                # In automatic mode, any failure of primary provider triggers fallback to secondary provider
                if policy == "automatic" and i == 0:
                    meta["fallback_attempted"] = True
                    meta["fallback_reason"] = f"{e.error_type} en {prov}: {e}"
                    continue
                else:
                    break

        # If fallback was attempted but no provider succeeded:
        meta["fallback_triggered"] = bool(meta.get("successful_provider") and meta["successful_provider"] != self.primary_provider)
        return None, meta
