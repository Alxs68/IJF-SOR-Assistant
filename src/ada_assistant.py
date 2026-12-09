"""
Arbitration Decision Assistant (ADA) for IJF-SOR-Assistant
==========================================================
Official Regulatory Framework: IJF Sport and Organisation Rules (14 August 2026)

Key Architectural Responsibilities:
1. Situation Taxonomy Analysis: Parses refereeing scenarios (scoring, penalties, medical, judogi, weight, repechage).
2. Evidence Coordination via RRE: Obtains direct and cross-referenced normative passages.
3. Multi-Rule Synthesis & Legal Logic: Disentangles rule interactions (e.g., shido vs hansoku-make, cadet restrictions).
4. Dual Generation Engine:
   - Online mode: Uses Gemini API when configured and within quota.
   - Deterministic Local Mode: Constructs structured legal arbitration briefs directly from verified text without hallucinations.
5. Official Deep Link Verification: Formats citations with clickable physical anchors (#page=X).
"""

import os
import json
import math
import re
import urllib.request
import urllib.error
from typing import Optional, Dict, Any, Tuple, List
from rre_engine import ReasoningRetrievalEngine, multi_event_budget as _me_budget, MULTI_EVENT_HARD_CAP as _ME_HARD_CAP
from citation_resolver import resolve_url, format_citations
from citation_render import article_ref
from corpus_config import get_active_corpus_config
import time
import contextvars
from llm_provider import (MultiProviderLLMManager, is_truncated as _is_truncated, query_budget_secs as _query_budget_secs,
                          request_timeout as _request_timeout, remaining_secs as _remaining_secs,
                          MIN_CALL_SECS as _MIN_CALL_SECS, env_int as _env_int,
                          TASK_DECOMPOSITION as _TASK_DECOMPOSITION, TASK_SYNTHESIS as _TASK_SYNTHESIS,
                          TASK_VERIFICATION as _TASK_VERIFICATION, LLMProviderError as _LLMProviderError,
                          paid_fallback_max_passages as _paid_fallback_max_passages,
                          QUERY_DECOMPOSITION_SCHEMA as _QUERY_DECOMPOSITION_SCHEMA,
                          ANALYSIS_SUB_ANSWERS_SCHEMA as _ANALYSIS_SUB_ANSWERS_SCHEMA,
                          ANALYSIS_RESPONSE_SCHEMA as _ANALYSIS_RESPONSE_SCHEMA,
                          SUB_ANSWER_VERDICTS as _SUB_ANSWER_VERDICTS)
import query_decomposition as _qd
# F4a: presupuesto y plazos PROPIOS del verificador V4 (su veredicto JSON juzga cada frase; un veredicto cortado deja
# frases sin juicio y la verificacion cae al modo REDUCIDA). Ajustables por entorno.
VERIFIER_DEFAULT_MAX_OUTPUT_TOKENS = 8192
VERIFIER_DEFAULT_TIMEOUT_SECS = 35
VERIFIER_DEFAULT_TOTAL_SECS = 60


def verifier_budget():
    """(max_output_tokens, thinking_budget|None, timeout_por_llamada, plazo_total) del verificador V4."""
    return (_env_int("ADA_VERIFIER_MAX_OUTPUT_TOKENS", VERIFIER_DEFAULT_MAX_OUTPUT_TOKENS, minimum=1),
            _env_int("ADA_VERIFIER_THINKING_BUDGET", None, minimum=0),
            _env_int("ADA_VERIFIER_TIMEOUT_SECS", VERIFIER_DEFAULT_TIMEOUT_SECS, minimum=1),
            _env_int("ADA_VERIFIER_TOTAL_SECS", VERIFIER_DEFAULT_TOTAL_SECS, minimum=1))

from response_structurer import (
    StructuredAnswer,
    parse_structured_response,
    build_deterministic_structured_answer
)
from normative_validator import NormativeValidator
from decision_integrity import DecisionIntegrityGate, parse_answer as _parse_answer
from answer_presentation import response_origin
from answer_presentation import evidence_used_enabled as _evidence_used_enabled, select_used_evidence as _select_used_evidence
import evidence_attribution as _attr
import evidence_reassembly as _reasm
import answer_verification as _v4
import semantic_cache as _semcache
from src.data_context import DataContext
try:
    from domain_lexicon import (ADA_SYNONYM_EXPANSIONS, SPANISH_TO_ENGLISH_SYNONYMS, JAPANESE_TERMS, SANCTION_TERMS,
                                apply_term_glossary, glossary_matches)
except ImportError:  # ejecucion como paquete src
    from src.domain_lexicon import (ADA_SYNONYM_EXPANSIONS, SPANISH_TO_ENGLISH_SYNONYMS, JAPANESE_TERMS, SANCTION_TERMS,
                                    apply_term_glossary, glossary_matches)
try:
    from corpus_manifest import documents_by_id as _manifest_documents
except ImportError:  # ejecucion como paquete src
    from src.corpus_manifest import documents_by_id as _manifest_documents

# ---- M9c: contexto auxiliar Padre-Hijo (niveles 2-3 del manifiesto) y directrices de sintesis arbitral ------------
# El RRE (M9b) entrega en retrieval_res['parent_child']['auxiliary'] los padres de la Guia Explicativa (nivel 2) y de
# los reglamentos complementarios (nivel 3). El SOR (nivel 1) sigue siendo la unica fuente decisoria y citable.
AUX_AUTHORITY_LEVELS = (2, 3)
AUX_MAX_ITEMS = 5
AUX_MAX_CHARS = 1200
AUX_AUTHORITY_LABEL = {
    2: "DOCTRINA INTERPRETATIVA OFICIAL, nivel 2",
    3: "REGLAMENTO COMPLEMENTARIO IJF, nivel 3",
}
AUX_ROLE_FALLBACK = {2: "DOCTRINA_INTERPRETATIVA", 3: "REGLAMENTO_COMPLEMENTARIO"}
DOCTRINE_QUOTES_KEY_TEXT = (
    '  "doctrine_quotes": [{"aux_ref": "marca del bloque complementario citado, ej: AUX-1", '
    '"quote": "fragmento LITERAL copiado de ese bloque (mínimo 6 palabras)", "supports": "interpretación respaldada"}],\n'
)
# M10c: consultas CONTRAST/CONDITIONAL (query_decomposition.query_shape) -> un escenario por rama.
SCENARIOS_KEY_TEXT = (
    '  "scenarios": [{"label": "rama de la consulta", "condition": "supuesto de hecho que la define", '
    '"verdict": "conclusión para esa rama, o la declaración de que no hay regulación expresa", '
    '"citations": ["SOR-2026-08-Pxxx-Sxxx o AUX-n que la respaldan; lista vacía si no hay"]}],\n'
)
_DOCTRINE_QUOTE_ITEM = {"type": "OBJECT",
                        "properties": {"aux_ref": {"type": "STRING"}, "quote": {"type": "STRING"},
                                       "supports": {"type": "STRING"}},
                        "required": ["aux_ref", "quote", "supports"],
                        "propertyOrdering": ["aux_ref", "quote", "supports"]}
_SCENARIO_ITEM = {"type": "OBJECT",
                  "properties": {"label": {"type": "STRING"}, "condition": {"type": "STRING"},
                                 "verdict": {"type": "STRING"},
                                 "citations": {"type": "ARRAY", "items": {"type": "STRING"}}},
                  "required": ["label", "condition", "verdict", "citations"],
                  "propertyOrdering": ["label", "condition", "verdict", "citations"]}


def analysis_schema(prompt, base):
    """Esquema estructurado (LLM_JSON_SCHEMA=1) del analisis: el base del proveedor mas las claves que el prompt pide
    (doctrine_quotes con bloques [AUX-n]; scenarios obligatorio en consultas CONTRAST/CONDITIONAL). Sin ellas, Gemini
    descartaria esas claves de la respuesta."""
    extra = {}
    if DOCTRINE_QUOTES_KEY_TEXT in prompt:
        extra["doctrine_quotes"] = {"type": "ARRAY", "items": _DOCTRINE_QUOTE_ITEM}
    if SCENARIOS_KEY_TEXT in prompt:
        extra["scenarios"] = {"type": "ARRAY", "items": _SCENARIO_ITEM}
    if not extra:
        return base
    base = base if isinstance(base, dict) else _ANALYSIS_RESPONSE_SCHEMA
    order = list(base.get("propertyOrdering") or [])
    pos = order.index("evidence_quotes") + 1 if "evidence_quotes" in order else len(order)
    return dict(base, properties=dict(base["properties"], **extra),
                required=list(base.get("required") or []) + (["scenarios"] if "scenarios" in extra else []),
                propertyOrdering=order[:pos] + list(extra) + order[pos:])


def _lexicon_terms(japanese_keys=(), sanction_keys=(), english_markers=()):
    """Terminos (minusculas, sin tildes) de domain_lexicon: claves japonesas con sus variantes y traducciones,
    variantes de sanciones y entradas ES->EN cuya traduccion contiene alguno de 'english_markers'."""
    terms = set()
    for key in japanese_keys:
        entry = JAPANESE_TERMS.get(key) or {}
        terms |= {key, *entry.get("variants", ()), *entry.get("en", ()), *entry.get("es", ())}
    for key in sanction_keys:
        terms |= set(SANCTION_TERMS.get(key) or ())
    for es, en in SPANISH_TO_ENGLISH_SYNONYMS.items():
        if any(m in str(en).lower() for m in english_markers):
            terms |= {es, *str(en).lower().split()}
    return {_fold(t) for t in terms if t and len(t) >= 3}


def _fold(text):
    import unicodedata
    return "".join(c for c in unicodedata.normalize("NFKD", str(text or "").lower()) if not unicodedata.combining(c))


def with_glossary_terms(translation, glossary):
    """M18: anade a la traduccion del modelo el equivalente oficial de cada termino del glosario que omitio (p. ej.
    «sorteos» traducido como «raffles» -> «... raffles (draw)»). Solo anade terminos oficiales de la propia
    consulta; nunca quita ni cambia lo que el modelo escribio."""
    text = translation or ""
    folded = _fold(text)
    missing = []
    for _es, en in glossary or ():
        options = [o.strip() for o in en.split(" / ") if o.strip()]
        if not any(re.search(r"(?<![\w-])" + re.escape(_fold(o)) + r"(?![\w-])", folded) for o in options):
            missing.append(options[0])
    missing = list(dict.fromkeys(missing))
    return f"{text} ({', '.join(missing)})" if missing else text


_SCORING_TERMS = _lexicon_terms(("ippon", "waza-ari", "waza-ari-awasete-ippon", "yuko"), (), ("scor",))
_PENALTY_TERMS = _lexicon_terms(("shido", "hansoku-make"), ("shido", "hansoku-make"), ("penalt", "infring"))


def _mentions(text, terms):
    folded = _fold(text)
    return any(re.search(r"(?<![a-z0-9])" + re.escape(t) + r"(?![a-z0-9])", folded) for t in terms)


def query_topics(*texts):
    """Temas estructurales de la consulta (puntuacion, sancion), derivados del lexico del dominio."""
    joined = " ".join(str(t or "") for t in texts)
    return {"scoring": _mentions(joined, _SCORING_TERMS), "penalty": _mentions(joined, _PENALTY_TERMS)}


_MANIFEST_TITLES: Optional[Dict[str, str]] = None


def _document_titles() -> Dict[str, str]:
    global _MANIFEST_TITLES
    if _MANIFEST_TITLES is None:
        try:
            _MANIFEST_TITLES = {d: (m.get("short_title") or m.get("title") or d)
                                for d, m in _manifest_documents().items()}
        except Exception:  # noqa: BLE001 - sin manifiesto el identificador del documento sirve de titulo
            _MANIFEST_TITLES = {}
    return _MANIFEST_TITLES


def auxiliary_context(retrieval_res, limit=AUX_MAX_ITEMS):
    """Padres auxiliares Padre-Hijo de nivel 2-3 como pasajes de apoyo (passage_id = chunk_id, text_original):
    primero el nivel 2 (doctrina interpretativa), despues el 3, cada uno en el orden de puntuacion del RRE."""
    if not isinstance(retrieval_res, dict) or retrieval_res.get("status") == "ABSTAIN":
        return []
    titles = _document_titles()
    out = []
    for ctx in (retrieval_res.get("parent_child") or {}).get("auxiliary") or []:
        if not isinstance(ctx, dict):
            continue
        try:
            level = int(ctx.get("authority_level") or 0)
        except (TypeError, ValueError):
            continue
        text = str(ctx.get("text") or "").strip()
        if level not in AUX_AUTHORITY_LEVELS or not text or not ctx.get("chunk_id"):
            continue
        if len(text) > AUX_MAX_CHARS:
            text = text[:AUX_MAX_CHARS].rsplit("\n", 1)[0] or text[:AUX_MAX_CHARS]
        doc_id = ctx.get("doc_id") or ""
        out.append({"passage_id": ctx["chunk_id"], "doc_id": doc_id, "authority_level": level,
                    "role": ctx.get("role") or AUX_ROLE_FALLBACK[level],
                    "document_title": titles.get(doc_id, doc_id), "heading": ctx.get("heading") or "",
                    "pages": list(ctx.get("pages") or []), "has_diagram": bool(ctx.get("has_diagram")),
                    "text_original": text})
    out.sort(key=lambda a: a["authority_level"])   # estable: conserva el orden del RRE dentro de cada nivel
    out = out[:limit]
    for n, a in enumerate(out, 1):   # M10c: marca del bloque en el prompt y en V4, en el orden entregado
        a["aux_ref"] = f"AUX-{n}"
    return out


def auxiliary_prompt_block(items):
    """Bloque del prompt con el contexto auxiliar: cada pasaje con su marca [AUX-n], su rol y su nivel."""
    blocks = []
    for a in items:
        pages = ", ".join(str(p) for p in a.get("pages") or []) or "?"
        blocks.append(f"[{a['aux_ref']}] {a['role']} — {a['document_title']} — {a['heading']} (pág. {pages}; "
                      f"{AUX_AUTHORITY_LABEL[a['authority_level']]}; fuente {a['passage_id']}):\n{a['text_original']}")
    return "\n\n· · ·\n\n".join(blocks)


def complementary_sources_rule(has_auxiliary):
    """Regla 11 (M10c, unifica las antiguas 11 y 15): fuentes no decisorias por marca y rol."""
    rule = ("11. Fuentes Complementarias No Decisorias (por marca y rol): el SOR 2026-08 (NORMA_PRIMARIA, nivel 1) es "
            "la norma base y la ÚNICA fuente decisoria; solo sus identificadores van en 'citations' y en "
            "'normative_basis'. (a) Los bloques [COMPLEMENTO-n] son material informativo: solo aclaran terminología o "
            "contexto de aplicación, no se citan y no fundamentan ninguna conclusión. ")
    if has_auxiliary:
        rule += ("(b) Los bloques [AUX-n] son documentos oficiales IJF no decisorios: DOCTRINA_INTERPRETATIVA (nivel 2, "
                 "Guía Explicativa) aclara cómo se aplica el SOR en el tatami; REGLAMENTO_COMPLEMENTARIO (nivel 3) solo "
                 "rige en su ámbito propio. Puedes mencionar un bloque en el texto con su marca exacta ([AUX-1], "
                 "[AUX-2]...) SOLO si copias su respaldo LITERAL en 'doctrine_quotes' con esa misma marca en 'aux_ref'; "
                 "una marca sin cita literal se retira. ")
    return rule + ("Vigencia: el SOR 2026-08 es la única edición vigente; las fuentes complementarias solo complementan "
                   "lo vigente y ninguna crea, amplía ni contradice una regla del SOR. Si una fuente complementaria "
                   "establece una sanción, prohibición, puntuación, criterio o ámbito de aplicación que los pasajes SOR "
                   "entregados no establecen para ese supuesto, o que los contradice, ese contenido NO es vigente: no lo "
                   "uses en ninguna conclusión ni lo copies en 'doctrine_quotes', y NO lo menciones en 'summary', "
                   "'normative_basis', 'conditions_and_exceptions', 'extended_analysis', 'sub_answers' ni 'scenarios', "
                   "ni como regla aplicable ni como alternativa operativa. Si mencionas la discrepancia, hazlo "
                   "EXCLUSIVAMENTE en 'limitations', indicando que esa sanción, infracción o prohibición carece de "
                   "tipificación en el texto vigente. Sí puedes usar la fuente complementaria que aclara cómo se aplica una regla "
                   "del SOR o delimita qué supuestos quedan dentro o fuera de ella. Toda conclusión se apoya en pasajes "
                   "SOR citados.\n")


NO_EXPRESS_REGULATION = _v4.NO_EXPRESS_REGULATION   # una sola definicion: V4 la aplica a las ramas sin respaldo
SCENARIO_MAX_SUBQUERIES = 3   # M12c: con 3+ subconsultas no se suman escenarios a 'sub_answers'


def scenarios_prompt(shape):
    """Regla 18 (M10c): analisis por escenarios para consultas CONTRAST/CONDITIONAL (solo estructura, sin casos)."""
    branches = " | ".join(f"«{b}»" for b in shape.get("branches") or [])
    return ("18. Análisis por Escenarios (consulta " + shape["type"] + "; ramas: " + branches + "): devuelve "
            "'scenarios' con UNA entrada por cada rama, en el mismo orden, sin omitir ninguna: 'label' (la rama), "
            "'condition' (supuesto de hecho que la define), 'verdict' (conclusión para esa rama) y 'citations' (los "
            "identificadores SOR o marcas [AUX-n] que la respaldan). El 'summary' empieza de forma NEUTRAL: nombra "
            "todas las ramas y no favorece ninguna como conclusión única. Si una rama no tiene respaldo en ningún "
            "pasaje entregado (SOR ni [AUX-n]), su 'verdict' declara expresamente: «" + NO_EXPRESS_REGULATION["es"] +
            "» y su 'citations' queda vacía; no fuerces citas ni omitas la rama.\n")


def arbitral_guidelines(topics):
    """Directrices estructurales de sintesis arbitral (M9c). Cada una se activa solo si la consulta trata su tema;
    ninguna sustituye a la evidencia: las cifras y condiciones se citan literalmente de los pasajes entregados. La
    jerarquia multifuente (antigua 15) va unificada en la regla 11 (complementary_sources_rule, M10c)."""
    rules = []
    if topics.get("scoring") and topics.get("penalty"):
        rules.append(
            "16. Principio de Ventaja Unilateral (falta leve previa y acción que continúa): dejar correr la acción tras "
            "una falta leve protege ÚNICAMENTE el ataque del atleta no infractor. Si el no infractor puntúa, se le "
            "otorga la puntuación y el infractor recibe la sanción que corresponda. Si el no infractor no puntúa, el "
            "infractor no puede obtener puntuación válida de una secuencia viciada por su propia infracción previa: se "
            "retrotrae a 'Mate!' y se aplica la sanción. Aplícalo citando los pasajes entregados (SOR o Guía) que lo "
            "respaldan; si no lo respaldan, decláralo en 'limitations'.\n")
    if topics.get("scoring"):
        # Validacion N1 del PO (2026-12-07) en forma estructural: AUD-01 prohibe conclusiones por consulta en la
        # politica del prompt, y la redaccion exacta de los criterios de caida debe salir del texto certificado.
        rules.append(
            "17. Integridad del Sistema de Puntuación: si los pasajes entregados definen varias puntuaciones, sus "
            "equivalencias o su acumulación (dos puntuaciones que equivalen a una superior), exponlas TODAS con su cita "
            "literal, sin omitir ninguna regla de acumulación vigente. Para distinguir puntuaciones por la forma de caída, "
            "usa los criterios geométricos exactos del texto certificado (eje de los hombros, ángulo, parte del cuerpo "
            "que toca el tatami) citándolos literalmente, sin redondearlos ni sustituirlos por criterios propios.\n")
    return "".join(rules)


# Contrato JSON de la llamada de analisis (claves y tipos). Lo usa la validacion de LLM_JSON_SCHEMA=1.
CONTRACT_STR_KEYS = ("summary", "normative_basis", "conditions_and_exceptions", "extended_analysis",
                     "limitations", "answerability")
CONTRACT_LIST_KEYS = ("citations", "evidence_quotes", "evidence_conflicts")
# F3: reintento COMPACTO cuando la respuesta anterior se corto por el limite de tokens (finish_reason MAX_TOKENS/length).
# Mismo contrato y mismas claves; solo se limita la extension. El DIG/V4 evalua la respuesta igual que siempre.
COMPACT_RETRY_DIRECTIVE = (
    "MODO COMPACTO OBLIGATORIO (la respuesta anterior superó el límite de salida y se cortó): devuelve el MISMO "
    "contrato JSON con TODAS sus claves, pero breve. evidence_quotes: como máximo 6 citas literales, las más "
    "pertinentes, cada una de una sola oración copiada exactamente; cita en los demás campos solo pasajes que tengan "
    "cita literal en evidence_quotes. summary: máximo 120 palabras. normative_basis: máximo 120 palabras. "
    "conditions_and_exceptions: máximo 100 palabras. extended_analysis: máximo 250 palabras (si hay varios estados o "
    "eventos, como máximo dos frases por estado). limitations: máximo 60 palabras. No repitas texto entre campos."
)


def _with_compact_directive(prompt):
    """Inserta COMPACT_RETRY_DIRECTIVE antes de la marca final 'Respuesta JSON:' (o al final si no existe)."""
    marker = "Respuesta JSON:"
    text = prompt or ""
    i = text.rfind(marker)
    if i < 0:
        return text + "\n\n" + COMPACT_RETRY_DIRECTIVE + "\n"
    return text[:i] + COMPACT_RETRY_DIRECTIVE + "\n" + text[i:]


def contract_problems(text, expected_sub_ids=()):
    """Lista de incumplimientos de FORMATO del contrato (vacia si es valido). No juzga el contenido.
    expected_sub_ids (M3): ids de las subconsultas; 'sub_answers' debe tener exactamente una entrada valida por id."""
    obj = _parse_answer(text)
    if not isinstance(obj, dict):
        return ["json_invalido"]
    probs = [f"falta:{k}" for k in CONTRACT_STR_KEYS + CONTRACT_LIST_KEYS if k not in obj]
    probs += [f"tipo:{k}" for k in CONTRACT_STR_KEYS if k in obj and not isinstance(obj[k], str)]
    probs += [f"tipo:{k}" for k in CONTRACT_LIST_KEYS if k in obj and not isinstance(obj[k], list)]
    for i, q in enumerate(obj.get("evidence_quotes") or []):
        if not isinstance(q, dict) or not all(isinstance(q.get(f), str) for f in ("passage_id", "quote")):
            probs.append(f"cita_mal_formada:{i}")
    if expected_sub_ids:
        probs += sub_answer_problems(obj, expected_sub_ids)
    return probs


# M3: subconsultas de la descomposicion previa (ADA_QUERY_DECOMPOSITION=1). El prompt las lista con sus ids tras esta
# marca; la llamada de analisis las lee de ahi para exigir 'sub_answers' (esquema y contrato) sin cambiar su firma.
SUB_ANSWERS_MARKER = "SUBCONSULTAS OBLIGATORIAS (ids:"
_SUB_IDS_RE = re.compile(re.escape(SUB_ANSWERS_MARKER) + r"\s*([^)]*)\)")


def expected_sub_ids(prompt):
    m = _SUB_IDS_RE.search(prompt or "")
    return [x.strip() for x in m.group(1).split(",") if x.strip()] if m else []


def sub_answer_problems(obj, expected_ids):
    """'sub_answers' cubre el 100 % de las subconsultas: una entrada por id esperado, con veredicto valido y texto."""
    items = obj.get("sub_answers")
    if not isinstance(items, list):
        return ["falta:sub_answers" if items is None else "tipo:sub_answers"]
    probs, seen = [], set()
    for i, it in enumerate(items):
        if not isinstance(it, dict) or not isinstance(it.get("id"), str) or not isinstance(it.get("answer"), str):
            probs.append(f"sub_answer_mal_formada:{i}")
            continue
        sid = it["id"].strip()
        if sid not in expected_ids:
            probs.append(f"sub_answer_desconocida:{sid}")
        elif sid in seen:
            probs.append(f"sub_answer_duplicada:{sid}")
        if str(it.get("verdict") or "").strip().upper() not in _SUB_ANSWER_VERDICTS:
            probs.append(f"sub_answer_veredicto:{sid}")
        if not it["answer"].strip():
            probs.append(f"sub_answer_vacia:{sid}")
        seen.add(sid)
    probs += [f"falta_sub_answer:{sid}" for sid in expected_ids if sid not in seen]
    return probs


# Precedencia temporal (M11e): en una secuencia de hechos de un mismo combate o procedimiento, un hecho anterior que
# un pasaje entregado declara terminal deja los posteriores en el terreno del supuesto alternativo. Solo estructura:
# que hecho es terminal lo dicen los pasajes, nunca el prompt.
TEMPORAL_PRECEDENCE_RULE = (
    "PRECEDENCIA TEMPORAL (hechos sucesivos de un mismo combate o procedimiento): "
    "(1) DEDUCCIÓN DE EFECTOS IMPLÍCITOS DE ESTADO: antes de responder cada subconsulta, traduce cada acción del relato "
    "a la consecuencia procedimental que le atribuyen los pasajes entregados, aunque el usuario no la nombre (por "
    "ejemplo, una intervención externa o una pausa obligatoria puede implicar la detención de la acción, y una "
    "detención producida cuando el tiempo reglamentario ya expiró puede cerrar el combate o el procedimiento salvo que "
    "los pasajes prevean un tiempo adicional). Encadena así los efectos solo cuando cada eslabón esté respaldado por un "
    "pasaje entregado y cita el identificador [SOR-...] de cada eslabón en la misma frase; sin pasaje para un eslabón, "
    "no lo deduzcas. (2) Después, antes de evaluar cada hecho, comprueba si un pasaje entregado establece que un hecho "
    "ANTERIOR de la secuencia (o su efecto implícito deducido en (1)) termina de inmediato el combate o el procedimiento. Si es así, dilo expresamente en el veredicto unificado ('summary') y en la respuesta de cada "
    "hecho posterior, con el identificador [SOR-...] del pasaje que establece esa terminación: los hechos posteriores "
    "solo tendrían efecto en el supuesto alternativo de que el hecho anterior no haya terminado el combate o el "
    "procedimiento (evalúalos así, como supuesto alternativo, y su veredicto es CONDICIONAL). Si ningún pasaje entregado "
    "establece esa terminación, no la asumas.")

# Veredicto arbitral (decision operativa primero). Se anade a la regla de 'summary' del contrato adaptativo y al
# veredicto unificado de las consultas compuestas (SUB_SUMMARY_TEXT).
REFEREE_VERDICT_RULE = (
    "DECISIÓN ARBITRAL: si la consulta pregunta qué debe determinar, cantar, señalar o hacer el árbitro, la primera "
    "frase es la decisión operativa en este orden: (1) la voz de mando o el gesto, (2) el resultado técnico o "
    "disciplinario, (3) la reanudación; omite la voz de mando, el gesto o la reanudación que los pasajes certificados "
    "no respalden. En ese caso no parafrasees el caso del usuario antes del veredicto ni abras con «Sí», «No» o un "
    "número de artículo. Si la acción no otorga puntuación, escribe «no otorga puntuación válida» y no enumeres "
    "puntuaciones que no figuren en tus citas. Cuando des dos o más cifras, indica qué mide cada una (tiempo, peso, "
    "distancia, número de sanciones…).")


def sub_answers_prompt(sub_queries):
    """Bloque del prompt con las subconsultas y las reglas de 'sub_answers' (solo estructura: sin casos)."""
    ids = [s["id"] for s in sub_queries]
    lines = "\n".join(f"- {s['id']}: {s.get('question_es') or s.get('technical_en')}" for s in sub_queries)
    return (
        f"{SUB_ANSWERS_MARKER} {', '.join(ids)}):\n{lines}\n"
        "Reglas de 'sub_answers': (a) una entrada por CADA id anterior, en el mismo orden, sin omitir ninguna ni añadir "
        "otras; (b) verdict: SI o NO si los pasajes lo resuelven; CONDICIONAL si depende de una condición que los "
        "pasajes establecen (indícala); SIN_RESPALDO si los pasajes entregados no contienen la regla necesaria (entonces "
        "'answer' indica qué falta, sin cifras ni reglas); (c) 'answer': 1 o 2 frases que aplican la norma al caso, con "
        "el identificador [SOR-...] del pasaje que la respalda y su fragmento literal en evidence_quotes; no reproduzcas "
        "ni expliques el contenido del artículo; (d) una subconsulta SIN_RESPALDO no impide responder las demás: "
        "answerability = RESPALDADA si al menos una subconsulta está respaldada; (e) " + TEMPORAL_PRECEDENCE_RULE
        + " (f) Cada 'answer' aporta el ángulo propio de su subconsulta y no repite frases ni párrafos de otra "
        "'answer' ni del 'summary'.\n"
    )


SUB_SUMMARY_TEXT = ('  "summary": "VEREDICTO UNIFICADO: en 1 a 3 frases, la resolución directa del caso que cruza las '
                    'respuestas de TODAS las subconsultas (Sí/No y sus condiciones), con el identificador '
                    '[SOR-2026-08-Pxxx-Sxxx] de cada regla aplicada. No repitas ni desarrolles el contenido de los '
                    'artículos: aplícalos al caso. Si alguna subconsulta quedó SIN_RESPALDO, dilo en una frase. '
                    'PROHIBIDO iniciar con introducciones, saludos o frases meta. ' + REFEREE_VERDICT_RULE + '",\n')
SUB_ANSWERS_KEY_TEXT = ('  "sub_answers": [{"id": "Q1", "verdict": "SI | NO | CONDICIONAL | SIN_RESPALDO", '
                        '"answer": "respuesta directa a esa subconsulta aplicada al caso, con el identificador '
                        '[SOR-...] del pasaje que la respalda. Una condición o excepción (p. ej. por categoría) que '
                        'ya integras en una answer NO se repite en conditions_and_exceptions"}],\n')
# Respuesta unica y validacion integral (ADA_UNIFIED_ANSWER=1). Reglas que la poda de frases accesorias puede
# resolver: solo cifras o terminos sin respaldo literal; cualquier otro fallo del DIG mantiene la abstencion.
PRUNABLE_CHECKS = {"DIG-06_CIFRAS_RESPALDADAS", "DIG-07_TERMINOS_RESPALDADOS"}
VISIBLE_FIELDS = ("summary", "normative_basis", "conditions_and_exceptions", "extended_analysis", "limitations")
PRUNE_NOTE = {
    "es": "Se omitió de esta respuesta información complementaria que no pudo verificarse literalmente en los pasajes del SOR citados.",
    "en": "Supplementary information that could not be verified literally in the cited SOR passages was omitted from this answer.",
}
# Verificacion V4 (ADA_VERIFICATION_V4=1): nota visible cuando el verificador retiro contenido sin respaldo.
# M17: degradacion escalonada del control normativo (sanitizador). Una referencia sin respaldo ya no abstiene toda la
# respuesta: (a) si es un articulo del SOR vigente no entregado, se entrega en un re-ensamblado dirigido; (b) si sigue
# sin respaldo, se retira solo la frase que la contiene; (c) se abstiene si cae la decision principal (summary) o si el
# hallazgo no es de una frase (semantico o de ambito) o falla un control duro del DIG.
SANITIZER_PRUNE_NOTE = {
    "es": "Se retiraron de esta respuesta {n} frase(s) que invocaban referencias sin respaldo en los pasajes del SOR entregados ({refs}).",
    "en": "{n} sentence(s) invoking references not supported by the delivered SOR passages were removed from this answer ({refs}).",
}
SANITIZER_FIELDS = ("summary", "normative_basis", "extended_analysis")


def _norm_unit(text):
    return re.sub(r"\s+", " ", str(text or "")).strip().casefold()


def prune_sentences(text, drop):
    """M17: retira de 'text' las frases (unidades de poda de V4) cuyo texto normalizado esta en 'drop'.
    Devuelve (texto, frases retiradas)."""
    units = _v4._units(text)
    if not units:
        return text, 0
    kept = [(i, u) for i, u in enumerate(units) if _norm_unit(u) not in drop]
    if len(kept) == len(units):
        return text, 0
    return _v4.tidy_punctuation(_v4._rejoin(text, units, kept)), len(units) - len(kept)


def prune_sentences_in_obj(obj, drop, lang_key):
    """M17: aplica la misma poda a la respuesta JSON del modelo (sub_answers, escenarios). Una subconsulta que se
    queda sin texto pasa a SIN_RESPALDO, como en V4: la falta de respaldo de una parte no abstiene el resto."""
    if isinstance(obj, dict):
        for k, v in list(obj.items()):
            if isinstance(v, str):
                obj[k] = prune_sentences(v, drop)[0]
            else:
                prune_sentences_in_obj(v, drop, lang_key)
        if "verdict" in obj and "answer" in obj and not str(obj.get("answer") or "").strip() \
                and obj.get("verdict") != "SIN_RESPALDO":
            obj.update(verdict="SIN_RESPALDO", answer=_v4.NO_SUPPORT_TEXT[lang_key])
    elif isinstance(obj, list):
        for i, v in enumerate(obj):
            if isinstance(v, str):
                obj[i] = prune_sentences(v, drop)[0]
            else:
                prune_sentences_in_obj(v, drop, lang_key)
    return obj


def _article_key(article_id):
    return re.sub(r"^(?:article|art\.?|art[ií]culo)\s*", "", str(article_id or "").strip(), flags=re.IGNORECASE).lower()


def sanitizer_article_targets(findings, delivered_ids, corpus):
    """M17 (a): pasajes del SOR vigente para los articulos que la respuesta invoca sin pasaje entregado. Primero el
    articulo exacto; si no existe, su primer subapartado. Sin pasaje real en el corpus no hay objetivo."""
    by_article = {}
    for pid in sorted(corpus):
        by_article.setdefault(_article_key(corpus[pid].get("article_id")), []).append(pid)
    out, seen = [], set(delivered_ids)
    for art in dict.fromkeys(f["value"] for f in findings if f.get("kind") == "article"):
        pids = by_article.get(art) or next((v for k, v in sorted(by_article.items()) if k.startswith(art + ".")), [])
        pid = next((x for x in pids if x not in seen), None)
        if pid:
            seen.add(pid)
            out.append(_reasm._record(pid, corpus, "", f"articulo invocado sin pasaje entregado: Art. {art}"))
    return out[:_reasm.MAX_TARGETS]


V4_PRUNE_NOTE = {
    "es": "Se retiró de esta respuesta contenido que no estaba respaldado por los pasajes del SOR citados.",
    "en": "Content not supported by the cited SOR passages was removed from this answer.",
}
CLARIFY_TEXT = {
    "es": ("La consulta admite interpretaciones con respuestas normativas distintas. Precise la consulta "
           "(por ejemplo, la competición, la categoría o la situación concreta) para obtener un dictamen fundamentado."),
    "en": ("The query admits interpretations with different normative answers. Please specify it "
           "(for example, the event, the category or the specific situation) to obtain a grounded ruling."),
}
# F6: prompt compactado (PAID_FALLBACK_MAX_PASSAGES) para el nivel de pago de la llamada de analisis EN CURSO. Un
# ContextVar es propio de cada hilo/contexto: dos consultas concurrentes sobre el mismo asistente (cache compartida de
# Streamlit) no se pisan; _call_llm conserva su firma (prompt) para los sustitutos de prueba.
_PAID_PROMPT: "contextvars.ContextVar[Optional[str]]" = contextvars.ContextVar("ada_paid_prompt", default=None)

_LINKED_ID = re.compile(r"\[((?:SOR|KUN|CHK)-[^\]\s]+)\]\([^)]*\)")
_STRUCK_ID = re.compile(r"~~\[((?:SOR|KUN|CHK)-[^\]\s]+)\]~~")


def _add_usage(total, step, usage, model=None):
    """Suma el uso de una llamada INTERNA (verificacion, reintento) al consumo de la MISMA consulta del usuario y lo
    desglosa por modelo para calcular el coste. No crea una consulta nueva: el contador lo incrementa solo la app."""
    if not isinstance(total, dict):
        return total
    usage = usage or {}
    p, c = int(usage.get("prompt_tokens", 0) or 0), int(usage.get("completion_tokens", 0) or 0)
    c += int(usage.get("thoughts_tokens", 0) or 0)   # razonamiento: se factura como salida
    total["prompt_tokens"] = int(total.get("prompt_tokens", 0) or 0) + p
    total["completion_tokens"] = int(total.get("completion_tokens", 0) or 0) + c
    total["total_tokens"] = total["prompt_tokens"] + total["completion_tokens"]
    total[step] = {"prompt_tokens": p, "completion_tokens": c, "total_tokens": p + c, "model": model}
    if model:
        by = total.setdefault("by_model", {})
        m = by.setdefault(model, {"prompt_tokens": 0, "completion_tokens": 0})
        m["prompt_tokens"] += p
        m["completion_tokens"] += c
    return total


def visible_text_for_validation(text, system_notes=()):
    """Texto visible tal como lo vera el usuario, devuelto a la forma que verifica el DIG: los enlaces de cita
    que anade format_citations vuelven a [ID] y se retiran las notas generadas por el sistema (no por el modelo)."""
    t = _STRUCK_ID.sub(r"[\1]", _LINKED_ID.sub(r"[\1]", text or ""))
    for note in system_notes:
        if note:
            t = t.replace(note, " ")
    return re.sub(r"[ \t]+\n", "\n", t).strip()


try:
    from src.document_validator import DocumentValidator
    from src.document_governance import (
        EvidenceItem,
        EvidenceRole,
        DocumentAuthority,
        ValidityStatus,
        EligibilityStatus,
        EvidenceBundle
    )
except ImportError:
    from document_validator import DocumentValidator
    from document_governance import (
        EvidenceItem,
        EvidenceRole,
        DocumentAuthority,
        ValidityStatus,
        EligibilityStatus,
        EvidenceBundle
    )

# AUD-04.2: role of a supplementary item is derived from its catalogue authority only.
# Tier 1 is never assigned here: supplementary material can never become primary norm.
_SUPPLEMENTARY_ROLE_BY_AUTHORITY = {
    DocumentAuthority.TIER_2_OFFICIAL_AMENDMENT: EvidenceRole.COMPLEMENTO_INTERPRETATIVO,
    DocumentAuthority.TIER_3_REFEREEING_INTERPRETATION: EvidenceRole.COMPLEMENTO_INTERPRETATIVO,
    DocumentAuthority.TIER_4_EDUCATIONAL_CONTEXT: EvidenceRole.MATERIAL_DIDACTICO,
    DocumentAuthority.TIER_5_AUDIOVISUAL_EVIDENCE: EvidenceRole.EVIDENCIA_AUDIOVISUAL,
}


class ArbitrationDecisionAssistant:
    """
    ADA: Dedicated judicial reasoning and arbitration assistant for the IJF SOR.
    """

    DEACTIVATED_SUPPLEMENTARY_CHUNK_IDS = frozenset({
        "CHK-KUN-NEW-001-003",  # source_kun_id: KUN-0075 (KUN-NEW-001)
        "CHK-KUN-NEW-003-003",  # source_kun_id: KUN-0003 (KUN-NEW-003)
    })
    DEACTIVATED_SUPPLEMENTARY_KUN_IDS = frozenset({
        "KUN-0075",
        "KUN-0003",
    })

    def __init__(
        self,
        base_dir="data/processed/rebuild_2026_08_corrected",
        allow_degraded: bool | None = None,
        llm_manager: Optional[MultiProviderLLMManager] = None,
        enable_shadow_mode_multisource: bool = False,
        data_context: Optional[DataContext] = None
    ):
        self.base_dir = base_dir
        self.rre = ReasoningRetrievalEngine(
            base_dir,
            allow_degraded=allow_degraded,
            enable_semantic_ranker=True,
            enable_referee_disambiguation=True,
            enable_ood_detector=True,
            enable_negative_domain_anchors=True,
            enable_shadow_mode_multisource=enable_shadow_mode_multisource,
            data_context=data_context
        )
        self.data_context = self.rre.data_context
        self.enable_shadow_mode_multisource = bool(self.rre.enable_shadow_mode_multisource)
        self.config = get_active_corpus_config()
        self.llm_manager = llm_manager or MultiProviderLLMManager()
        self.api_key = self.llm_manager.gemini_api_key
        self.doc_validator = DocumentValidator()

    def _is_supplementary_retrieval_enabled(self) -> bool:
        """Verifica si la recuperación suplementaria está explícitamente activada por RRE_ENABLE_SHADOW_MODE_MULTISOURCE."""
        env_val = os.environ.get("RRE_ENABLE_SHADOW_MODE_MULTISOURCE")
        if env_val is not None:
            return env_val.strip().lower() in {"1", "true", "yes", "on"}
        if hasattr(self, "enable_shadow_mode_multisource"):
            return bool(self.enable_shadow_mode_multisource)
        rre_obj = getattr(self, "rre", None)
        if hasattr(rre_obj, "enable_shadow_mode_multisource"):
            return bool(rre_obj.enable_shadow_mode_multisource)
        return False

    def _invoke_llm(self, prompt: str, task: Optional[str] = None, json_mode: bool = False, json_schema: Any = False,
                    deadline: Optional[float] = None) -> Tuple[Optional[str], Dict[str, Any]]:
        """Una llamada al gestor de 3 niveles (gemini_free -> groq_free -> gemini_paid). 'task' elige el modelo Gemini
        (M1 descomposicion, M3 sintesis); sin tarea, el modelo configurado (traduccion). Plazo y tarea viajan como
        parametros de la llamada: el gestor y el asistente son compartidos entre consultas concurrentes (F6)."""
        kw: Dict[str, Any] = {}
        if task:
            kw["task"] = task
        if deadline is not None:
            kw["deadline"] = deadline
        paid_prompt = _PAID_PROMPT.get() if task == _TASK_SYNTHESIS else None
        if paid_prompt:
            kw["paid_prompt"] = paid_prompt
        if json_mode:
            return self.llm_manager.generate_with_fallback(
                prompt, json_mode=True, **({"json_schema": json_schema} if json_schema else {}), **kw)
        return self.llm_manager.generate_with_fallback(prompt, **kw)

    def _call_llm(self, prompt: str) -> Tuple[Optional[str], Dict[str, Any]]:
        """Invokes the LLM through the 3-tier router (gemini_free -> groq_free -> gemini_paid).

        La llamada de ANALISIS -la que lleva el contrato JSON con "evidence_quotes"- es la tarea M3 (modelo de
        sintesis, plazo global); el resto (traduccion) usa el modelo configurado. Con LLM_JSON_MODE=1 (desactivado
        por defecto) el analisis pide al proveedor salida JSON garantizada; la traduccion no cambia."""
        if '"evidence_quotes"' not in (prompt or ""):
            return self._invoke_llm(prompt)
        # F3: plazo global de la fase de analisis (niveles + reintento); ver LLM_QUERY_BUDGET_SECS.
        # F6: variable local de la llamada (antes atributo de la instancia, compartido entre consultas concurrentes).
        budget = _query_budget_secs()
        deadline = (time.time() + budget) if budget else None
        return self._call_analysis_llm(prompt, deadline=deadline)

    def _call_analysis_llm(self, prompt: str, deadline: Optional[float] = None) -> Tuple[Optional[str], Dict[str, Any]]:
        """Llamada de ANALISIS (la que lleva el contrato con "evidence_quotes"), bajo el plazo global de _call_llm."""
        route = {"task": _TASK_SYNTHESIS, "deadline": deadline}
        if os.environ.get("LLM_JSON_MODE", "").strip() == "1":
            if os.environ.get("LLM_JSON_SCHEMA", "").strip() != "1":
                return self._invoke_llm(prompt, json_mode=True, **route)
            # LLM_JSON_SCHEMA=1: esquema estructurado obligatorio (Gemini) + validacion del contrato y
            # UN reintento controlado si la respuesta no es JSON valido o no cumple el contrato. El DIG
            # evalua despues la respuesta igual que siempre; esto no relaja ningun control.
            # M3: con subconsultas en el prompt, esquema con 'sub_answers' obligatorio y contrato que exige el 100 %.
            sub_ids = expected_sub_ids(prompt)
            schema = analysis_schema(prompt, _ANALYSIS_SUB_ANSWERS_SCHEMA if sub_ids else True)
            text, meta = self._invoke_llm(prompt, json_mode=True, json_schema=schema, **route)
            problems = contract_problems(text, sub_ids) if text else ["sin_texto"]
            attempts = [{"provider": (meta or {}).get("successful_provider"), "problems": problems,
                         "finish_reason": (meta or {}).get("finish_reason"), "truncated": bool((meta or {}).get("truncated"))}]
            all_metas = [meta or {}]
            compact = bool(text and problems and (meta or {}).get("truncated"))
            retry_skipped = None
            if text and problems and deadline is not None and _remaining_secs(deadline) < _MIN_CALL_SECS:
                retry_skipped = "plazo_global_agotado"
            elif text and problems:
                # F3: si la respuesta se corto, se reintenta en MODO COMPACTO (repetir el mismo prompt se cortaria igual).
                retry_prompt = _with_compact_directive(prompt) if compact else prompt
                text2, meta2 = self._invoke_llm(retry_prompt, json_mode=True, json_schema=schema, **route)
                problems2 = contract_problems(text2, sub_ids) if text2 else ["sin_texto"]
                attempts.append({"provider": (meta2 or {}).get("successful_provider"), "problems": problems2,
                                 "finish_reason": (meta2 or {}).get("finish_reason"),
                                 "truncated": bool((meta2 or {}).get("truncated"))})
                all_metas.append(meta2 or {})
                if text2:
                    text, meta = text2, meta2
            meta = dict(meta or {})
            meta["json_contract"] = {"attempts": attempts, "valid": not attempts[-1]["problems"],
                                     "compact_retry": compact and len(attempts) > 1}
            if retry_skipped:
                meta["json_contract"]["retry_skipped"] = retry_skipped
            meta["calls"] = [c for m in all_metas for c in (m.get("calls") or [])]
            if len(all_metas) > 1:
                # Consumo real: el reintento tambien se factura; se suman los tokens de TODOS los intentos.
                usage = {}
                for m in all_metas:
                    for k, v in (m.get("token_usage") or {}).items():
                        if isinstance(v, (int, float)):
                            usage[k] = usage.get(k, 0) + (v or 0)
                meta["attempts_token_usage"] = [m.get("token_usage") for m in all_metas]
                meta["token_usage"] = usage
                meta["model_versions"] = [m.get("model_version") for m in all_metas]
            return text, meta
        return self._invoke_llm(prompt, **route)

    @staticmethod
    def _contract_texts(unified: bool) -> dict:
        """Textos del contrato de respuesta. unified=False devuelve los textos ANTERIORES sin cambios (respuesta en
        dos niveles); unified=True (ADA_UNIFIED_ANSWER=1) el contrato de respuesta unica, completa y verificada."""
        if not unified:
            return {
                'title': "CONTRATO OBLIGATORIO DE RESPUESTA EN DOS NIVELES:\n",
                'summary': '  "summary": "Nivel 1: RESPUESTA DIRECTA Y OPERATIVA, concisa y proporcional a la consulta. Debe responder de inmediato qué establece la norma, especificando cifras exactas, límites, tolerancias, sanciones o decisiones según corresponda y su referencia normativa rectora ([Regla X / Art. Y / Pág. Z]). PROHIBIDO iniciar con introducciones, saludos o frases meta como \'A continuación se expone el razonamiento\', \'El análisis arbitral determina\', \'En este documento\'. La primera palabra debe ser la respuesta concreta.",\n',
                'normative_basis': '  "normative_basis": "Nivel 2: Artículos, reglas y apartados aplicables con citas exactas de los identificadores entre corchetes [SOR-2026-08-Pxxx-Sxxx] y números de página.",\n',
                'conditions': '  "conditions_and_exceptions": "Condiciones específicas, excepciones reglamentarias, restricciones por categoría (ej. cadetes/juniors) y notas técnicas. Si la consulta es simple o fáctica y no existen excepciones reglamentarias aplicables, responde exactamente: \\"No aplica\\".",\n',
                'extended': '  "extended_analysis": "Explicación detallada de cómo se aplica la norma al caso planteado, procedimiento arbitral paso a paso y aplicación práctica. Para preguntas fácticas directas (ej. duración del combate, dimensiones del tatami), responde exactamente: \\"No aplica\\".",\n',
                'limitations': '  "limitations": "Límites de la evidencia disponible y aspectos no expresamente contemplados en los extractos adjuntos. Si el texto normativo primario certificado responde de manera completa, indubitable y autosuficiente a la consulta, responde exactamente: \\"Ninguna\\".",\n',
                'answerability': '  "answerability": "RESPALDADA si los pasajes SOR certificados responden la consulta; EVIDENCIA_INSUFICIENTE en caso contrario (entonces no formules dictamen).",\n',
                'rule7': "7. Enfoque Directo en Consulta Simple: Si la consulta es concreta y unívoca, entrega una respuesta inmediata, concisa y operativa en Nivel 1 (summary), respaldada por su referencia rectora y proporcional a la consulta.\n",
                'rule10_spec': "   - Especificaciones Técnicas (equipamiento, judogi, medidas, tiempos): Responde primero la especificación concreta consultada tal como figura en los pasajes certificados, con su cita. Segrega los requisitos conexos en 'conditions_and_exceptions' o 'extended_analysis' sin mezclarlos con la especificación consultada.\n",
                'rule13': "13. Respaldo Literal Verificable: Cada pasaje SOR citado debe tener en 'evidence_quotes' al menos un fragmento copiado LITERALMENTE de ese pasaje. Toda cifra, plazo, medida o sanción de 'summary', 'normative_basis' o 'conditions_and_exceptions' debe aparecer en esos fragmentos. Si el fragmento citado tiene cerca una excepción o condición (except, unless, however, although, only...) o una remisión a otro artículo, cita también esa excepción literalmente. Nunca cites texto de los bloques [COMPLEMENTO-n] como respaldo. Si no puedes respaldar literalmente la respuesta con los pasajes certificados, usa answerability = EVIDENCIA_INSUFICIENTE.\n",
            }
        if _v4.enabled():
            return ArbitrationDecisionAssistant._v4_contract_texts()
        if os.environ.get("ADA_ADAPTIVE_ANSWER", "").strip() == "1":
            return ArbitrationDecisionAssistant._adaptive_contract_texts()
        return {
            'title': "CONTRATO OBLIGATORIO DE RESPUESTA ÚNICA Y COMPLETA (todo lo que escribas se muestra al usuario en una sola respuesta y se verifica contra tus citas literales; no habrá ampliación posterior):\n",
            'summary': '  "summary": "RESPUESTA DIRECTA Y COMPLETA a la consulta, proporcional a su complejidad. La primera frase responde concretamente (cifras exactas, límites, tolerancias, sanciones o decisiones) con su referencia [SOR-2026-08-Pxxx-Sxxx]. Si la consulta tiene varias partes, respóndelas todas. Si la consulta no es un dato simple, termina con una conclusión breve. PROHIBIDO iniciar con introducciones, saludos o frases meta.",\n',
            'normative_basis': '  "normative_basis": "Regla normativa aplicable: artículos y apartados que fundamentan la respuesta, con sus identificadores entre corchetes [SOR-2026-08-Pxxx-Sxxx] y números de página.",\n',
            'conditions': '  "conditions_and_exceptions": "SOLO condiciones, requisitos, excepciones o diferencias entre categorías o modalidades que CAMBIAN la respuesta a esta consulta, cada una con su identificador [SOR-...] y con su fragmento literal en evidence_quotes. No incluyas requisitos conexos, notas técnicas ni datos que no se hayan preguntado. Si no existen, responde exactamente: \\"No aplica\\".",\n',
            'extended': '  "extended_analysis": "Solo si la consulta plantea un caso, una situación o un procedimiento: aplicación de la norma al caso, escenarios y consecuencias normativas, sin cifras ni datos que no figuren en tus citas literales; identifica toda interpretación con \\"Interpretación normativa:\\". Para preguntas fácticas directas responde exactamente: \\"No aplica\\".",\n',
            'limitations': '  "limitations": "Lo que los pasajes certificados no determinan y que sea relevante para la consulta (evidencia parcial, aspectos no regulados expresamente). Si los pasajes responden de manera completa e indubitable, responde exactamente: \\"Ninguna\\".",\n',
            'answerability': '  "answerability": "RESPALDADA si los pasajes SOR certificados responden la consulta; REQUIERE_ACLARACION si la consulta admite interpretaciones con respuestas normativas distintas y no puede responderse responsablemente sin precisarla; en particular, si la consulta NO indica la modalidad, el tipo de evento, la categoría o la situación y los pasajes contienen reglas DISTINTAS para distintas modalidades, eventos, categorías o situaciones (entonces escribe en summary SOLO la pregunta de aclaración con las alternativas posibles, sin cifras ni reglas); EVIDENCIA_INSUFICIENTE en caso contrario (entonces no formules dictamen).",\n',
            'rule7': "7. Respuesta Única, Completa y Proporcional: Entrega en esta única respuesta todo lo necesario para resolver la consulta (respuesta directa, regla aplicable y, solo si son pertinentes, condiciones, excepciones, diferencias entre categorías y consecuencias). No habrá ampliación posterior. No añadas información complementaria que no ayude a responder; una consulta concreta recibe una respuesta concreta.\n",
            'rule10_spec': "   - Especificaciones Técnicas (equipamiento, judogi, medidas, tiempos): Responde la especificación concreta consultada tal como figura en los pasajes certificados, con su cita. No añadas requisitos conexos que no se hayan preguntado.\n",
            'rule13': "13. Respaldo Literal Verificable: Cada pasaje SOR citado debe tener en 'evidence_quotes' al menos un fragmento copiado LITERALMENTE de ese pasaje. Toda cifra, plazo, medida, sanción, condición o excepción de CUALQUIER campo de texto ('summary', 'normative_basis', 'conditions_and_exceptions', 'extended_analysis' y 'limitations') debe aparecer en esos fragmentos; si no puedes citarla literalmente, no la escribas. Si el fragmento citado tiene cerca una excepción o condición (except, unless, however, although, only...) o una remisión a otro artículo, cita también esa excepción literalmente. Nunca cites texto de los bloques [COMPLEMENTO-n] como respaldo. Si no puedes respaldar literalmente la respuesta con los pasajes certificados, usa answerability = EVIDENCIA_INSUFICIENTE. Ausencias: no afirmes que el SOR «no establece», «no especifica» o «no regula» algo; si los pasajes entregados no lo contienen, indícalo solo en 'limitations' como «los pasajes entregados no contienen…». No generalices una regla de un evento, modalidad o categoría a otros.\n",
        }

    @staticmethod
    def _v4_contract_texts() -> dict:
        """Contrato adaptativo ajustado a la verificacion V4 (ADA_VERIFICATION_V4=1): (a) las excepciones se citan
        solo si cambian la respuesta a ESTA consulta (las cercanas no preguntadas no se exigen: V4 completa las
        pertinentes); (b) si los pasajes no contienen lo preguntado se dice en 'summary', sin cifras ni reglas, con
        answerability = EVIDENCIA_INSUFICIENTE (respuesta negativa verificada). El resto, identico al adaptativo."""
        t = dict(ArbitrationDecisionAssistant._adaptive_contract_texts())
        near = ("Si el fragmento citado tiene cerca una excepción o condición (except, unless, however, although, "
                "only...) o una remisión a otro artículo, cita también esa excepción literalmente.")
        absent_start = "Ausencias: no afirmes que el SOR"
        absent_end = "como «los pasajes entregados no contienen…»."
        r13 = t["rule13"].replace(near, "Si una excepción o condición cambia la respuesta a ESTA consulta, inclúyela "
                                        "con su fragmento literal; no añadas excepciones que no afecten a lo preguntado.")
        a, b = r13.find(absent_start), r13.find(absent_end)
        if a >= 0 and b > a:
            r13 = (r13[:a] + "Ausencias: si los pasajes entregados no contienen lo que se pregunta, escribe en 'summary' "
                   "«Los pasajes del SOR 2026 entregados no contienen…» (sin cifras ni reglas) y usa answerability = "
                   "EVIDENCIA_INSUFICIENTE; si solo falta una parte, responde las partes respaldadas y declara la parte "
                   "ausente en 'limitations' como «los pasajes entregados no contienen…»." + r13[b + len(absent_end):])
        t["rule13"] = r13
        t["answerability"] = t["answerability"].replace(
            "EVIDENCIA_INSUFICIENTE si los pasajes no responden ninguna parte de la consulta (entonces no formules dictamen).",
            "EVIDENCIA_INSUFICIENTE si los pasajes no responden ninguna parte de la consulta (entonces escribe en "
            "summary solo que los pasajes entregados no contienen esa información, sin cifras ni reglas).")
        return t

    @staticmethod
    def _adaptive_contract_texts() -> dict:
        """Respuesta unica ADAPTATIVA (ADA_ADAPTIVE_ANSWER=1, con ADA_UNIFIED_ANSWER=1). Mismas claves JSON y mismo
        control literal que el contrato unificado; cambia la extension segun el tipo de consulta (puntual, general,
        caso, varias facetas) y admite la respuesta PARCIAL. No relaja ninguna exigencia de citas."""
        return {
            'title': "CONTRATO OBLIGATORIO DE RESPUESTA ÚNICA Y COMPLETA, ADAPTADA A LA CONSULTA (todo lo que escribas se muestra al usuario en una sola respuesta y se verifica contra tus citas literales; no habrá ampliación posterior):\n",
            'summary': '  "summary": "RESPUESTA DIRECTA. La primera frase responde concretamente la consulta con su referencia [SOR-2026-08-Pxxx-Sxxx]. Ajusta la extensión al TIPO de consulta: (a) DATO PUNTUAL (una cifra, un plazo, una medida, si algo está permitido): respuesta breve con solo las condiciones imprescindibles para que sea correcta; (b) CONSULTA GENERAL sobre un tema (cómo debe ser, cómo funciona, qué reglas aplican): explicación integral de TODAS las disposiciones pertinentes de los pasajes certificados, organizada en apartados breves (requisitos generales, especificaciones y medidas, diferencias por categoría o sexo, control y verificación, consecuencias), sin limitarte al primer pasaje; (c) CASO o SITUACIÓN: decisión normativa y su fundamento; (d) VARIAS FACETAS o varias preguntas: responde cada una. No repitas en summary lo que pondrás en otros campos. PROHIBIDO iniciar con introducciones, saludos o frases meta. ' + REFEREE_VERDICT_RULE + '",\n',
            'normative_basis': '  "normative_basis": "Regla normativa aplicable: artículos y apartados que fundamentan la respuesta, con sus identificadores entre corchetes [SOR-2026-08-Pxxx-Sxxx] y números de página; si intervienen varios artículos, indica cómo se relacionan (regla general, regla especial, remisión).",\n',
            'conditions': '  "conditions_and_exceptions": "Condiciones, EXCEPCIONES, PROHIBICIONES y RESTRICCIONES de los pasajes certificados pertinentes para la consulta, cada una con su identificador [SOR-...] y su fragmento literal en evidence_quotes, diferenciando la regla general de sus excepciones. En una consulta puntual, solo las que cambian la respuesta; en una consulta general o un caso, todas las pertinentes al tema preguntado. Si no existen, responde exactamente: \\"No aplica\\".",\n',
            'extended': '  "extended_analysis": "Solo si la consulta plantea un caso, una situación o un procedimiento: aplicación de la norma al caso, escenarios y consecuencias normativas, sin cifras ni datos que no figuren en tus citas literales; identifica toda interpretación con \\"Interpretación normativa:\\". En los demás casos responde exactamente: \\"No aplica\\".",\n',
            'limitations': '  "limitations": "Lo que los pasajes certificados no determinan y que sea relevante para la consulta. Si una PARTE de la consulta no está en los pasajes, indícalo aquí como «los pasajes entregados no contienen…» y responde igualmente las partes respaldadas. Si los pasajes responden de manera completa, responde exactamente: \\"Ninguna\\".",\n',
            'answerability': '  "answerability": "RESPALDADA si los pasajes SOR certificados responden la consulta o al menos una parte sustancial de ella (las partes no respaldadas se declaran en limitations); REQUIERE_ACLARACION si la consulta admite interpretaciones con respuestas normativas distintas y no puede responderse responsablemente sin precisarla; en particular, si la consulta NO indica la modalidad, el tipo de evento, la categoría o la situación y los pasajes contienen reglas DISTINTAS para distintas modalidades, eventos, categorías o situaciones (entonces escribe en summary SOLO la pregunta de aclaración con las alternativas posibles, sin cifras ni reglas); EVIDENCIA_INSUFICIENTE si los pasajes no responden ninguna parte de la consulta (entonces no formules dictamen).",\n',
            'rule7': "7. Respuesta Única, Completa y Proporcional: Entrega en esta única respuesta todo lo necesario para resolver la consulta. Una consulta puntual recibe una respuesta puntual; una consulta general recibe una explicación integral que incluya las relaciones entre artículos, condiciones, excepciones, restricciones y prohibiciones pertinentes que figuren en los pasajes. No resumas omitiendo condiciones importantes. No conviertas recomendaciones ni inferencias en reglas oficiales.\n",
            'rule10_spec': "   - Especificaciones Técnicas (equipamiento, judogi, medidas, tiempos): Responde la especificación consultada tal como figura en los pasajes certificados, con su cita. Si la consulta es general sobre el equipamiento, expón todas las especificaciones, controles y consecuencias pertinentes que contengan los pasajes.\n",
            'rule13': "13. Respaldo Literal Verificable: Cada pasaje SOR citado debe tener en 'evidence_quotes' al menos un fragmento copiado LITERALMENTE de ese pasaje. Toda cifra, plazo, medida, sanción, condición o excepción de CUALQUIER campo de texto ('summary', 'normative_basis', 'conditions_and_exceptions', 'extended_analysis' y 'limitations') debe aparecer en esos fragmentos: incluye en evidence_quotes un fragmento literal por cada cifra y por cada término técnico japonés que escribas; si no puedes citarlo literalmente, no lo escribas. Si el fragmento citado tiene cerca una excepción o condición (except, unless, however, although, only...) o una remisión a otro artículo, cita también esa excepción literalmente. Nunca cites texto de los bloques [COMPLEMENTO-n] como respaldo. Si no puedes respaldar literalmente ninguna parte de la respuesta con los pasajes certificados, usa answerability = EVIDENCIA_INSUFICIENTE. Ausencias: no afirmes que el SOR «no establece», «no especifica» o «no regula» algo; si los pasajes entregados no lo contienen, indícalo solo en 'limitations' como «los pasajes entregados no contienen…». No generalices una regla de un evento, modalidad o categoría a otros. Formato de las citas: copia cada fragmento EXACTAMENTE como aparece, sin «...» ni omisiones internas (si necesitas dos partes separadas, usa dos elementos de evidence_quotes); escribe cada número de artículo o apartado precedido de «Art.» (p. ej. «Art. X.Y»); no repitas cifras de la pregunta (años, edades, pesos) que no figuren en tus citas.\n",
        }

    @staticmethod
    def _rigor_rule() -> str:
        """Regla 14 del prompt (ADA_PROMPT_RIGOR=1; desactivada por defecto). Generica: no menciona
        consultas, articulos ni casos concretos."""
        if os.environ.get("ADA_PROMPT_RIGOR", "").strip() != "1":
            return ""
        return (
            "14. Correspondencia Estricta entre Afirmaciones y Citas: "
            "(a) Toda cifra (números, plazos, medidas, edades, rangos o cantidades) que escribas en 'summary', "
            "'normative_basis' o 'conditions_and_exceptions' debe figurar textualmente en al menos uno de tus "
            "'evidence_quotes'; si no puedes citarla literalmente, no la escribas. "
            "(b) Toda excepción, condición, salvedad o restricción normativa que menciones debe tener su propia cita "
            "literal en 'evidence_quotes'; si no puedes citarla, no la menciones. "
            "(c) No agregues datos, condiciones, categorías ni interpretaciones que no estén en los pasajes que citas. "
            "(d) Cada elemento de 'evidence_quotes' debe respaldar específicamente la afirmación indicada en su campo "
            "'supports'; no uses una cita para respaldar una afirmación distinta de la que contiene.\n"
        )

    def _translate_to_technical_english(self, query: str, allow_llm: bool = True) -> str:
        """
        Translates a Spanish judo query into concise, official technical English for
        accurate cross-lingual retrieval against the IJF SOR corpus, while strictly
        preserving Japanese judo terminology (Ippon, Shido, Hansoku-make, etc.).
        Falls back to original query if not in Spanish or if translation fails.
        allow_llm=False (M1): solo la proyeccion local, sin llamar al modelo (el proveedor ya fallo en esta consulta).
        """
        if not query or not isinstance(query, str):
            return ""

        q_clean = query.strip()
        q_lower = q_clean.lower()
        # Consulta en UNA linea (vinetas como «contexto • vineta • vineta»): el modelo no la parte en lineas.
        q_prompt = " ".join(_qd.flatten_bullets(q_clean).split())

        # Check for Spanish markers (accented chars, ñ, universal Spanish stopwords, or judo keywords)
        has_spanish_chars = bool(re.search(r"[áéíóúüñ¿¡]", q_lower))
        spanish_keywords = {
            "duracion", "duración", "sancion", "sanción", "sanciones", "combate", "combates",
            "tiempo", "tiempos", "regla", "reglas", "cabeza", "pesaje", "medida", "medidas",
            "area", "área", "tatami", "cuanto", "cuánto", "cuanta", "cuánta", "cuantos", "cuántos",
            "cuales", "cuáles", "cual", "cuál", "como", "cómo", "que", "qué", "cuando", "cuándo",
            "quien", "quién", "quienes", "quiénes", "puede", "pueden", "debe", "deben",
            "descalificacion", "descalificación", "descalificado", "descalificados",
            "inmovilizacion", "inmovilización", "inmovilizaciones", "estrangulacion", "estrangulación",
            "luxacion", "luxación", "proyeccion", "proyección", "proyecciones", "lanzamiento",
            "agarre", "agarres", "entrenador", "entrenadores", "arbitro", "árbitro", "arbitros",
            "puente", "prohibido", "permitido", "falta", "faltas", "castigo", "castigos", "insulto",
            "insultos", "insulta", "agrede", "agresion", "agresión", "golpe", "procede", "reverse",
            "saludo", "saludos", "saludar", "reverencia", "equipo", "equipos", "mixto", "mixtos",
            "mixta", "mixtas", "tolerancia", "presentarse", "presenta", "presentan", "comparecer",
            "comparecencia", "incomparecencia", "llamada", "antes", "despues", "competencia",
            "el", "la", "los", "las", "un", "una", "unos", "unas", "de", "del", "al", "en", "por",
            "para", "con", "sin", "sobre", "entre", "es", "son", "se", "su", "sus", "este", "esta"
        }
        tokens = set(re.findall(r"\b[a-zA-Záéíóúüñ]{2,}\b", q_lower))
        has_spanish_keywords = bool(tokens & spanish_keywords)

        # R2 (auditoria de trazabilidad; ADA_TRANSLATE_ANY_LANG=1, desactivado por defecto): toda consulta que no
        # este en ingles se traduce (portugues, frances...), no solo la espanola, y la traduccion debe ser fiel.
        any_lang = os.environ.get("ADA_TRANSLATE_ANY_LANG", "").strip() == "1"
        if any_lang:
            from decision_integrity import query_language as _qlang
            if _qlang(q_clean) == "en" and not has_spanish_chars:
                return q_clean
        elif not has_spanish_chars and not has_spanish_keywords:
            return q_clean

        # M18: terminos del glosario oficial presentes en la consulta («sorteos» = draw, no «raffles»).
        glossary = glossary_matches(_fold(q_prompt))
        prompt = (
            "You are an expert official IJF (International Judo Federation) translator and terminology specialist.\n"
            + ("Translate the following judo inquiry from its original language (Spanish, Portuguese, French or any other) into concise, precise technical English for retrieval against the official IJF Sport and Organisation Rules (SOR 2026).\n"
               if any_lang else
               "Translate the following judo inquiry from Spanish into concise, precise technical English for retrieval against the official IJF Sport and Organisation Rules (SOR 2026).\n")
            +
            "CRITICAL RULES:\n"
            "1. Strictly preserve every official Japanese judo term exactly as the user spelled it.\n"
            "2. Express colloquial, descriptive or informal wording with the normative vocabulary an official rulebook "
            "would use for the same action, actor or situation, without changing what is asked.\n"
            "3. Translate terminology only: do NOT add penalties, scores, outcomes, article numbers or numeric values that are not present in the user query.\n"
            "4. Output ONLY the translated technical English query without any explanation, markdown formatting, quotes, or trailing notes.\n"
            + ("5. Faithful translation: apart from the wording of rule 2, do not add words or concepts that are not in the query "
               "(no other sports, systems, bodies, procedures or judo topics). If the query is not about judo, translate it literally.\n"
               if any_lang else "")
            # ADA_TRANSLATE_FAITHFUL=1: la traduccion se usa para recuperar y para verificar la pertinencia (DIG-05);
            # una lista de palabras clave pierde elementos de la pregunta y anade otros ("regulations").
            + ("6. Write ONE complete English question, not a list of keywords. Keep every element of the original "
               "question (subject, category, object, condition and what is asked: amount, consequence, permission...) "
               "and nothing else. Do not replace a specific element by generic words such as 'regulations' or 'rules'.\n"
               if os.environ.get("ADA_TRANSLATE_FAITHFUL", "").strip() == "1" else "")
            + (("7. Use these official SOR terms for the following expressions of the query: "
                + "; ".join(f"'{es}' = {en}" for es, en in glossary) + ".\n") if glossary else "")
            + "\n"
            f"Query to translate: {q_prompt}\n"
            "English translation:"
        )

        try:
            if not allow_llm:
                raise RuntimeError("traduccion local: proveedor no disponible en esta consulta")
            llm_res = self._call_llm(prompt)
            raw_text = None
            trans_meta = {}
            if isinstance(llm_res, tuple) and len(llm_res) >= 2:
                raw_text, trans_meta = llm_res[0], llm_res[1]
            elif isinstance(llm_res, str):
                raw_text = llm_res

            self._last_translation_usage = trans_meta.get("token_usage", {
                "prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0
            })

            if raw_text and isinstance(raw_text, str):
                cleaned = raw_text.strip().strip('"\'`')
                lines = [l.strip() for l in cleaned.splitlines() if l.strip()]
                if len(lines) > 1 and lines[0].lower().startswith(("here is", "translation:")):
                    lines = lines[1:]   # preambulo en su propia linea
                if lines:
                    # Una traduccion repartida en varias lineas (p. ej. una por vineta) se conserva entera; antes solo
                    # quedaba la primera y se perdian las preguntas (caso en vivo «apoyar vs. clavarse»).
                    candidate = " • ".join(lines) if len(lines) > 1 and "•" in q_prompt else lines[0]
                    if not candidate.lower().startswith(("here is", "translation:", "i cannot", "lo siento")):
                        if len(candidate) >= 3:
                            return with_glossary_terms(candidate, glossary)
        except Exception:
            pass

        # Proyeccion local sin modelo: solo el lexico central (domain_lexicon.SPANISH_TO_ENGLISH_SYNONYMS, via el
        # RRE); las palabras sin entrada se conservan tal cual. Se descartan solo palabras funcionales del espanol.
        # Phase 6 (C2): tokens are read with accented letters intact (\w is Unicode-aware) so that words
        # such as "cómo" or "dimensión" are not split into fragments.
        spanish_function_words = {
            "como", "cual", "cuales", "cuando", "donde", "que", "quien", "quienes", "cuanto", "cuantos",
            "lo", "le", "les", "me", "nos", "pero", "sobre", "hasta", "durante", "desde", "hacia",
            "este", "esta", "estos", "estas", "ese", "esa", "esos", "esas", "eso", "esto",
            "y", "o", "u", "e", "ni", "a", "ante", "tras", "segun", "mediante", "cuya", "cuyo",
        }
        proj_parts = []
        for w in re.findall(r"[\w\-]{2,}", apply_term_glossary(_fold(q_lower))):
            clean_w = w.replace("á", "a").replace("é", "e").replace("í", "i").replace("ó", "o").replace("ú", "u").replace("ñ", "n").replace("ü", "u")
            if clean_w in spanish_function_words:
                continue
            if clean_w in self.rre.SPANISH_TO_ENGLISH_SYNONYMS:
                proj_parts.append(self.rre.SPANISH_TO_ENGLISH_SYNONYMS[clean_w])
            elif clean_w not in {"en", "la", "de", "del", "por", "para", "con", "el", "los", "las", "un", "una", "al", "es", "son", "se", "su", "sus", "cual", "que"}:
                proj_parts.append(clean_w)
        if proj_parts:
            # Deduplicate repeated tokens produced by overlapping dictionary expansions, keeping order.
            seen_tokens = set()
            unique_tokens = []
            for token in " ".join(proj_parts).split():
                if token not in seen_tokens:
                    seen_tokens.add(token)
                    unique_tokens.append(token)
            return " ".join(unique_tokens)

        return q_clean

    def analyze_situation(self, situation_query: str, top_k: int = 5, language: Optional[str] = None):
        """Ciclo ADA completo; anade 'response_origin' (origen real de la respuesta: LLM, LOCAL, ACLARACION o
        SIN_RESPUESTA) derivado del flujo ejecutado. M11d: una consulta casi identica a otra ya certificada
        reutiliza su respuesta (semantic_cache, ADA_SEMANTIC_CACHE=1) sin llamar al modelo."""
        cache = self._semantic_cache()
        if cache is not None:
            hit, info = cache.lookup(situation_query, language=language, top_k=top_k)
            if hit is not None:
                hit.update(query=situation_query, semantic_cache=info,
                           token_usage={"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0})
                return hit
        self._last_search_query_en = None
        decomposition_state: Dict[str, Any] = {}   # M1: descomposicion de ESTA consulta (se reutiliza al re-ensamblar)
        res = self._analyze_situation_core(situation_query, top_k=top_k, language=language,
                                           decomposition_state=decomposition_state)
        targets = res.pop("_reassembly_targets", None) if isinstance(res, dict) else None
        if targets and _reasm.reassembly_enabled():
            # Re-ensamblado dirigido (un solo intento): se entregan ademas los pasajes reales que la respuesta o el
            # DIG senalaron como necesarios; la nueva respuesta pasa de nuevo TODAS las validaciones.
            first = {"status": res.get("status"), "mode": res.get("mode"),
                     "failed_checks": ((res.get("decision_integrity") or {}).get("failed_checks"))}
            res2 = self._analyze_situation_core(situation_query, top_k=top_k, language=language,
                                                extra_related=targets,
                                                search_query_en_override=self._last_search_query_en,
                                                decomposition_state=decomposition_state)
            if isinstance(res2, dict):
                res2.pop("_reassembly_targets", None)
                res2["reassembly"] = {"added": [t["passage_id"] for t in targets],
                                      "reasons": [t["relation"] for t in targets], "first_attempt": first}
                # El primer intento tambien consumio tokens de ESTA consulta: se suman (no es una consulta nueva).
                u1 = res.get("token_usage") or {}
                if isinstance(res2.get("token_usage"), dict) and u1.get("total_tokens"):
                    _add_usage(res2["token_usage"], "first_attempt_tokens", u1,
                               (res.get("llm_meta") or {}).get("successful_model"))
                res = res2
        if isinstance(res, dict):
            res["response_origin"] = response_origin(res)
            if decomposition_state.get("value") is not None:
                res["query_decomposition"] = decomposition_state["value"]
        if cache is not None:
            cache.store(situation_query, res, language=language, top_k=top_k)
        return res

    def _semantic_cache(self):
        """Cache semantica del asistente (M11d) sobre el modelo denso del RRE; None si esta apagada o sin modelo."""
        if not _semcache.enabled():
            return None
        cache = getattr(self, "_semcache", None)
        if cache is None:
            model = getattr(getattr(self, "rre", None), "dense_model", None)
            if model is None:
                return None
            cache = _semcache.SemanticCache(lambda text: model.encode(text, normalize_embeddings=True),
                                            corpus_version=str((getattr(self, "config", None) or {}).get("version_label", "")))
            self._semcache = cache
        return cache

    def _call_decomposition_llm(self, prompt: str) -> Tuple[Optional[str], Dict[str, Any]]:
        """Llamada de descomposicion (M1): modelo economico de la tarea, JSON con su esquema propio."""
        return self._invoke_llm(prompt, task=_TASK_DECOMPOSITION, json_mode=True, json_schema=_QUERY_DECOMPOSITION_SCHEMA)

    def _bullet_decomposition(self, query: str, max_n: int) -> Optional[Dict[str, Any]]:
        """M11d: con 2 o mas vinetas explicitas, descomposicion determinista sin el modelo descomponedor. Solo se
        traduce la consulta (prompt corto); si la traduccion conserva las vinetas, cada subconsulta recibe su
        formulacion inglesa, y si no, se recupera con el texto original (como el respaldo estructural)."""
        if not _qd.explicit_bullets(query):
            return None
        self._last_translation_usage = {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}
        # La traduccion conserva solo la primera linea de la salida: se traduce la consulta en una linea.
        search_en = self._translate_to_technical_english(_qd.flatten_bullets(query))
        decomposition = _qd.bullet_decomposition(query, search_en, max_n)
        if decomposition is None:
            return None
        english = _qd.bullet_decomposition(search_en, search_en, max_n) if search_en and search_en != query else None
        if english and len(english["sub_queries"]) == len(decomposition["sub_queries"]):
            for sub, en in zip(decomposition["sub_queries"], english["sub_queries"]):
                sub["technical_en"] = en["question_es"]
        decomposition["model"] = None
        return decomposition

    def _decompose_query(self, query: str) -> Dict[str, Any]:
        """Subconsultas atomicas + consulta completa en ingles tecnico en UNA llamada (sustituye a la traduccion).
        Si el modelo falla, la traduccion local y la division por interrogantes; si su salida no es valida, la
        traduccion habitual y la misma division. Nunca lanza excepcion."""
        max_n = _qd.max_subqueries()
        bullets = self._bullet_decomposition(query, max_n)
        if bullets is not None:
            return bullets
        text, meta = None, {}
        try:
            res = self._call_decomposition_llm(_qd.build_prompt(query, max_n))
            if isinstance(res, tuple) and len(res) >= 2:
                text, meta = res[0], dict(res[1] or {})
            elif isinstance(res, str):
                text = res
        except Exception as exc:  # el respaldo estructural cubre cualquier fallo del proveedor
            meta = {"errors": {"decomposition": str(exc)[:200]}}
        self._last_translation_usage = meta.get("token_usage") or {
            "prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}
        decomposition = _qd.parse_and_validate(text, query, max_n) if text else None
        if decomposition is None:
            reason = "proveedor_no_disponible" if not text else "salida_no_valida"
            decomp_usage = dict(self._last_translation_usage)
            self._last_translation_usage = {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}
            search_en = self._translate_to_technical_english(query, allow_llm=bool(text))
            trans_usage = getattr(self, "_last_translation_usage", None) or {}
            # Se suman los tokens de las dos llamadas de la fase previa (descomposicion + traduccion de respaldo).
            self._last_translation_usage = {k: int(decomp_usage.get(k, 0) or 0) + int(trans_usage.get(k, 0) or 0)
                                            for k in ("prompt_tokens", "completion_tokens", "total_tokens")}
            decomposition = _qd.structural_fallback(query, search_en, max_n)
            decomposition["fallback_reason"] = reason
        decomposition["model"] = meta.get("successful_model")
        return decomposition

    def _analyze_situation_core(self, situation_query: str, top_k: int = 5, language: Optional[str] = None,
                                extra_related=None, search_query_en_override=None, decomposition_state=None):
        """
        Executes complete ADA arbitration reasoning cycle:
        1. Retrieval of evidence via RRE.
        2. Checking for abstention.
        3. Multi-rule analysis and context compilation.
        4. LLM synthesis with two-tier contract or structured local brief.
        5. Citing verified articles and PDF pages with physical anchors.
        """
        # Fast pre-check: if query contains clear negative domain anchors (e.g. NBA, Formula 1), abstain without LLM translation cost
        try:
            from negative_domain_anchor_scoring import NegativeDomainAnchorScorer
            neg_check = NegativeDomainAnchorScorer.score_negative_domain(situation_query)
            if neg_check.is_ood:
                retrieval_res = self.rre.retrieve(situation_query, top_k=top_k, expand_graph=False)
                # AUD-04.1: supplementary documents never turn an out-of-domain query into a normative one.
                if retrieval_res.get("status") == "ABSTAIN":
                    abstain_msg = (
                        f"⚠️ **Abstención Normativa Oficial ({self.config['version_label']})**\n\n"
                        "La situación o consulta planteada no encuentra respaldo ni evidencia suficiente en los artículos "
                        "certificados del reglamento deportivo y de organización de la IJF (SOR 2026-08).\n\n"
                        "*Por razones de rigor técnico y arbitral, el asistente no formula suposiciones no documentadas.*"
                    )
                    return {
                        "status": "ABSTAIN",
                        "query": situation_query,
                        "analysis": abstain_msg,
                        "structured_answer": {
                            "summary": abstain_msg,
                            "normative_basis": "",
                            "citations": [],
                            "conditions_and_exceptions": "",
                            "extended_analysis": "",
                            "limitations": "Consulta fuera del dominio reglamentario certificado o evidencia insuficiente.",
                            "is_structured": True
                        },
                        "evidence": [],
                        "related_passages": [],
                        "engine": "ADA-RRE-v2",
                        "rre_operating_mode": retrieval_res.get("operating_mode", "UNKNOWN"),
                        "degradation_reason": retrieval_res.get("degradation_reason"),
                        "source_sha256_verified": retrieval_res.get("source_sha256_verified", False),
                        "token_usage": {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}
                    }
        except Exception:
            pass

        # M1 (ADA_QUERY_DECOMPOSITION=1): una sola llamada previa descompone la consulta en subconsultas atomicas y
        # da su formulacion tecnica; sustituye a la traduccion. Se calcula una vez por consulta (re-ensamblado incluido).
        decomposition = None
        if decomposition_state is not None and "value" in decomposition_state:
            decomposition = decomposition_state["value"]
        elif _qd.enabled():
            decomposition = self._decompose_query(situation_query)
            if decomposition_state is not None:
                decomposition_state["value"] = decomposition
        if search_query_en_override:
            search_query_en = search_query_en_override
        elif decomposition is not None:
            search_query_en = decomposition["search_query_en"]
        else:
            search_query_en = self._translate_to_technical_english(situation_query)
        self._last_search_query_en = search_query_en

        # Deteccion estructural de consultas narrativas secuenciales multi-evento (sin sobrecosto en consultas simples)
        multi_event_info = (
            self._detect_multi_event_query(situation_query)
            if top_k >= 2
            else {"is_multi_event": False, "clauses": []}
        )
        multi_event_active = False
        decomp_budget = None   # M2: (pasajes por subconsulta, total) cuando se recupera por la descomposicion
        decomp_rre, decomp_dom = _qd.retrieval_lists(decomposition) if decomposition else ([], [])
        if (decomposition and decomposition.get("is_compound") and len(decomp_rre) >= 2 and top_k >= 2
                and hasattr(self.rre, "retrieve_multi_event")):
            # M2: subconsultas de la descomposicion recuperadas en paralelo, con presupuesto proporcional
            # (k = max(K_MIN, ceil(B_MAX / n)); total = min(12, max(B_MAX, n * K_MIN))) y deduplicacion en cascada.
            decomp_budget = _me_budget(len(decomp_rre))
            sub_ids = [s.get("id") for s in decomposition.get("sub_queries") or []]
            retrieval_res = self.rre.retrieve_multi_event(
                search_query_en,
                sub_queries=decomp_rre,
                top_k=top_k,
                max_merged_evidence=decomp_budget[1],
                sub_top_k=decomp_budget[0],
                expand_graph=True,
                domain_query=situation_query,
                sub_domain_queries=decomp_dom if len(decomp_dom) == len(decomp_rre) else None,
                balanced_budget=True,
                sub_ids=sub_ids if len(sub_ids) == len(decomp_rre) else None,
            )
            multi_event_active = bool((retrieval_res.get("multi_event") or {}).get("enabled"))
        elif multi_event_info.get("is_multi_event"):
            # Divisor heuristico por clausulas (sin descomposicion M1): se queda en 5. M9c probo el limite comun (7):
            # los fragmentos pierden contexto y la evidencia del Art. 8 desaparece (test_runon_llm_english_...).
            # El limite de 7 rige en la descomposicion M1 (query_decomposition.max_subqueries).
            target_max_subs = 5 if multi_event_info.get("word_count", 0) >= 75 else 4
            orig_sub_queries = self._decompose_multi_event_query(situation_query, max_subqueries=target_max_subs)
            en_sub_queries = (
                self._decompose_multi_event_query(search_query_en, max_subqueries=target_max_subs)
                if search_query_en and search_query_en.strip().lower() != situation_query.strip().lower()
                else []
            )
            if len(en_sub_queries) >= 2:
                sub_queries_for_rre = en_sub_queries
                sub_domains_for_rre = (
                    orig_sub_queries if len(orig_sub_queries) == len(en_sub_queries) else None
                )
            else:
                sub_queries_for_rre = orig_sub_queries
                sub_domains_for_rre = orig_sub_queries

            if len(sub_queries_for_rre) >= 2 and hasattr(self.rre, "retrieve_multi_event"):
                max_merged_ev = min(7, max(6, top_k + 2))
                retrieval_res = self.rre.retrieve_multi_event(
                    search_query_en,
                    sub_queries=sub_queries_for_rre,
                    top_k=top_k,
                    max_merged_evidence=max_merged_ev,
                    sub_top_k=4,
                    expand_graph=True,
                    domain_query=situation_query,
                    sub_domain_queries=sub_domains_for_rre,
                )
                multi_event_active = bool((retrieval_res.get("multi_event") or {}).get("enabled"))
            else:
                retrieval_res = self.rre.retrieve(
                    search_query_en, top_k=top_k, expand_graph=True, domain_query=situation_query
                )
        else:
            retrieval_res = self.rre.retrieve(
                search_query_en, top_k=top_k, expand_graph=True, domain_query=situation_query
            )

        # Retrieve authorized supplementary official sources (Shadow / Sidecars TIER_2 / TIER_3)
        supp_results = []
        if self._is_supplementary_retrieval_enabled():
            try:
                supp_results = self.rre.retrieve_supplementary(situation_query, min_score=2.0)
                if not supp_results and search_query_en != situation_query:
                    supp_results = self.rre.retrieve_supplementary(search_query_en, min_score=2.0)
            except Exception:
                supp_results = []

        evidence = retrieval_res.get("evidence", []) if retrieval_res.get("status") != "ABSTAIN" else []
        related = retrieval_res.get("related_passages", []) if retrieval_res.get("status") != "ABSTAIN" else []
        if multi_event_active and decomp_budget is not None:
            # M2: el RRE ya entrega la seleccion equilibrada y deduplicada; aqui solo se respeta el tope duro. No se
            # re-poda ni se promueven otros pasajes, para no dejar a ninguna subconsulta sin su evidencia. El mismo
            # paquete va al generador y al verificador.
            evidence = list(evidence)[:decomp_budget[1]]
            room = max(0, min(1, _ME_HARD_CAP - len(evidence)))
            ev_ids = {e.get("passage_id") for e in evidence}
            related = [r for r in related if r.get("passage_id") not in ev_ids][:room]
        elif multi_event_active:
            target_ev_cap = min(7, max(6, top_k + 2))
            if evidence:
                evidence, related = self._preserve_clause_evidence(
                    evidence, related, retrieval_res, top_k=max(target_ev_cap, len(evidence))
                )
                evidence, related = self._budget_multi_event_evidence(
                    evidence, related, target_max=target_ev_cap, max_related=1
                )
        else:
            if evidence:
                evidence, related = self._preserve_clause_evidence(evidence, related, retrieval_res, top_k=top_k)
        if evidence and extra_related:
            have = {p.get("passage_id") for p in [*evidence, *related]}
            related = related + [r for r in extra_related if r.get("passage_id") not in have]

        # AUD-04.1: without primary SOR evidence, supplementary material cannot keep the query open.
        if not evidence:
            abstain_msg = (
                f"⚠️ **Abstención Normativa Oficial ({self.config['version_label']})**\n\n"
                "La situación o consulta planteada no encuentra respaldo ni evidencia suficiente en los artículos "
                "certificados del reglamento deportivo y de organización de la IJF (SOR 2026-08).\n\n"
                "*Por razones de rigor técnico y arbitral, el asistente no formula suposiciones no documentadas.*"
            )
            return {
                "status": "ABSTAIN",
                "query": situation_query,
                "analysis": abstain_msg,
                "structured_answer": {
                    "summary": abstain_msg,
                    "normative_basis": "",
                    "citations": [],
                    "conditions_and_exceptions": "",
                    "extended_analysis": "",
                    "limitations": "Consulta fuera del dominio reglamentario certificado o evidencia insuficiente.",
                    "is_structured": True
                },
                "evidence": [],
                "related_passages": [],
                "engine": "ADA-RRE-v2",
                "rre_operating_mode": retrieval_res.get("operating_mode", "UNKNOWN"),
                "degradation_reason": retrieval_res.get("degradation_reason"),
                "source_sha256_verified": retrieval_res.get("source_sha256_verified", False),
                "token_usage": {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}
            }

        # Document Authority & Validity Gate via DocumentValidator
        candidate_items = []
        # Primary and cross-referenced SOR passages must traverse the same
        # certification path before they can be placed in the reasoning context.
        for ev in [*evidence, *related]:
            candidate_items.append(
                EvidenceItem(
                    evidence_id=ev.get("passage_id", "UNKNOWN"),
                    document_id="DOC-SOR-2026-08",
                    content_text=ev.get("text_original") or "Contenido no disponible",
                    role=EvidenceRole.NORMA_PRIMARIA,
                    authority=DocumentAuthority.TIER_1_NORMATIVE_PRIMARY,
                    validity=ValidityStatus.VIGENTE,
                    eligibility=EligibilityStatus.ELIGIBLE_DECISORIA,
                    semantic_relevance_score=min(1.0, max(0.0, float(ev.get("score", 0.5)))),
                    article_number=article_ref(ev.get("article_id")) or None,
                    page_number=ev.get("page"),
                    paragraph_or_section=ev.get("title"),
                    url_reference=ev.get("source_url")
                )
            )

        # AUD-04.2: authority, validity and eligibility of supplementary material are read
        # only from the document catalogue. Unregistered documents are discarded.
        supp_catalog = {}
        for supp in supp_results:
            supp_id = supp.get("chunk_id") or supp.get("passage_id")
            supp_kun_id = supp.get("source_kun_id") or (supp.get("metadata") or {}).get("source_kun_id")
            if supp_id in self.DEACTIVATED_SUPPLEMENTARY_CHUNK_IDS or supp_kun_id in self.DEACTIVATED_SUPPLEMENTARY_KUN_IDS:
                continue
            supp_text = (supp.get("content_text") or supp.get("text") or "").strip()
            doc_meta = self.doc_validator.get_document(supp.get("document_id") or "")
            role = _SUPPLEMENTARY_ROLE_BY_AUTHORITY.get(doc_meta.authority) if doc_meta else None
            if not supp_id or not supp_text or role is None:
                continue
            supp_catalog[supp_id] = doc_meta
            candidate_items.append(
                EvidenceItem(
                    evidence_id=supp_id,
                    document_id=doc_meta.document_id,
                    content_text=supp_text,
                    role=role,
                    authority=doc_meta.authority,
                    validity=doc_meta.validity,
                    eligibility=doc_meta.determine_eligibility(),
                    semantic_relevance_score=min(1.0, max(0.0, float(supp.get("confidence_score") or 0.0))),
                    article_number=supp.get("article_id"),
                    page_number=supp.get("page"),
                    paragraph_or_section=supp.get("title"),
                    url_reference=supp.get("source_url")
                )
            )

        bundle_id = f"BND-{abs(hash(situation_query)) % 1000000:06d}"
        certified_bundle = self.doc_validator.build_certified_bundle(
            bundle_id=bundle_id,
            query_text=search_query_en,
            candidate_items=candidate_items
        )

        if certified_bundle.abstention_required or not certified_bundle.is_sufficient_for_decision:
            reason_text = certified_bundle.abstention_reason or "Evidencia documental insuficiente para emitir dictamen normativo vinculante."
            abstain_msg = (
                f"⚠️ **Abstención Normativa Oficial ({self.config['version_label']})**\n\n"
                f"{reason_text}\n\n"
                "*Por gobernanza documental, el asistente no emite dictámenes sin respaldo de la norma primaria vigente.*"
            )
            return {
                "status": "ABSTAIN",
                "query": situation_query,
                "analysis": abstain_msg,
                "structured_answer": {
                    "summary": abstain_msg,
                    "normative_basis": "",
                    "citations": [],
                    "conditions_and_exceptions": "",
                    "extended_analysis": "",
                    "limitations": reason_text,
                    "is_structured": True
                },
                "evidence": [],
                "related_passages": [],
                "engine": "ADA-RRE-v2",
                "rre_operating_mode": retrieval_res.get("operating_mode", "UNKNOWN"),
                "degradation_reason": retrieval_res.get("degradation_reason"),
                "source_sha256_verified": retrieval_res.get("source_sha256_verified", False),
                "certified_bundle": certified_bundle.model_dump()
            }

        # The EvidenceBundle is the sole source of evidence eligible for the
        # reasoning context and citations.  Retrieval output is only a
        # candidate until it has survived this gate.
        evidence, related, supp_results = self._filter_certified_evidence(
            evidence, related, supp_results, certified_bundle
        )

        # A certified decision must retain at least one direct Tier 1 passage.
        # Do not turn related or supplementary material into a decisive answer.
        if not evidence:
            reason_text = "Abstención por ausencia de evidencia primaria certificada directa para la decisión."
            abstain_msg = (
                f"⚠️ **Abstención Normativa Oficial ({self.config['version_label']})**\n\n"
                f"{reason_text}\n\n"
                "*Por gobernanza documental, el asistente no emite dictámenes sin respaldo de la norma primaria vigente.*"
            )
            return {
                "status": "ABSTAIN",
                "query": situation_query,
                "analysis": abstain_msg,
                "structured_answer": {
                    "summary": abstain_msg,
                    "normative_basis": "",
                    "citations": [],
                    "conditions_and_exceptions": "",
                    "extended_analysis": "",
                    "limitations": reason_text,
                    "is_structured": True,
                },
                "evidence": [],
                "related_passages": [],
                "engine": "ADA-RRE-v2",
                "rre_operating_mode": retrieval_res.get("operating_mode", "UNKNOWN"),
                "degradation_reason": retrieval_res.get("degradation_reason"),
                "source_sha256_verified": retrieval_res.get("source_sha256_verified", False),
                "certified_bundle": certified_bundle.model_dump(),
            }

        # Build context for reasoning (con presupuesto adaptativo y poda estructural en multi-evento)
        sub_queries_for_window = (
            list((retrieval_res.get("multi_event") or {}).get("sub_queries") or [])
            if multi_event_active else []
        )
        raw_context_words = 0
        delivered_context_words = 0
        pruned_passage_ids: List[str] = []

        def _render_passage_text_for_prompt(p_item: dict) -> str:
            nonlocal raw_context_words, delivered_context_words
            orig_txt = (p_item.get("text_original") or "").strip()
            orig_wc = len(orig_txt.split())
            raw_context_words += orig_wc
            if multi_event_active and orig_wc > 450:
                target_wc = min(280, max(210, int(orig_wc * 0.32)))
                window_txt = self._extract_structural_passage_window(
                    orig_txt,
                    query=situation_query,
                    search_query_en=search_query_en,
                    sub_queries=sub_queries_for_window,
                    max_words=target_wc,
                )
                new_wc = len(window_txt.split())
                delivered_context_words += new_wc
                if new_wc < orig_wc and p_item.get("passage_id"):
                    pruned_passage_ids.append(p_item["passage_id"])
                return window_txt
            delivered_context_words += orig_wc
            return orig_txt

        context_blocks = []
        for ev in evidence:
            ev_txt = _render_passage_text_for_prompt(ev)
            context_blocks.append(
                f"[{ev['passage_id']}] {ev['title']} ({article_ref(ev.get('article_id')) or 'Art. ?'}, "
                f"Pág. {ev['page']}):\n"
                f"{ev_txt}"
            )
        for rel in related:
            rel_txt = _render_passage_text_for_prompt(rel)
            context_blocks.append(
                f"[{rel['passage_id']}] {rel['title']} ({article_ref(rel.get('article_id')) or 'Art. ?'}, "
                f"Pág. {rel['page']}) [Referencia Cruzada desde {rel['source_seed']}]:\n"
                f"{rel_txt}"
            )

        context_budget_meta = {
            "raw_words": raw_context_words,
            "delivered_words": delivered_context_words,
            "reduction_pct": (
                round(100.0 * (raw_context_words - delivered_context_words) / raw_context_words, 1)
                if raw_context_words > 0 else 0.0
            ),
            "pruned_passage_ids": pruned_passage_ids,
        }

        # AUD-04.3: supplementary material goes in a separate block, explicitly non-decisive and
        # without citable identifiers; it is never part of the certified normative context.
        supp_blocks = []
        supplementary_context = []
        for idx, supp in enumerate(supp_results, 1):
            supp_id = supp.get("chunk_id") or supp.get("passage_id")
            doc_meta = supp_catalog.get(supp_id)
            if doc_meta is None:
                continue
            supp_text = (supp.get("content_text") or supp.get("text") or "").strip()
            if len(supp_text) > 1500:
                supp_text = supp_text[:1497].rsplit(" ", 1)[0] + "..."
            supp_blocks.append(
                f"[COMPLEMENTO-{idx}] {supp.get('title', '')} "
                f"(documento complementario {doc_meta.authority.value}; NO DECISORIO):\n{supp_text}"
            )
            supplementary_context.append({
                "chunk_id": supp_id,
                "document_id": doc_meta.document_id,
                "title": supp.get("title", ""),
                "authority": doc_meta.authority.value,
                "validity": doc_meta.validity.value,
                "decisive": False,
            })
        supp_context = "\n\n---\n\n".join(supp_blocks)

        # M9c: contexto auxiliar Padre-Hijo (Guia Explicativa, nivel 2; reglamentos complementarios, nivel 3).
        # Va en un bloque propio, etiquetado por autoridad; V4 lo acepta como respaldo literal no decisorio.
        aux_items = auxiliary_context(retrieval_res)
        aux_context = auxiliary_prompt_block(aux_items)
        synthesis_topics = query_topics(situation_query, search_query_en)
        shape = _qd.query_shape(situation_query)   # M10c: CONTRAST/CONDITIONAL -> un escenario por rama

        full_context = "\n\n---\n\n".join(context_blocks)

        import decision_integrity as _dig_mod
        unified = bool(_dig_mod.FIX_ALL_VISIBLE_FIELDS)
        T = self._contract_texts(unified)
        # M3: subconsultas de la descomposicion recuperadas por separado (M2) -> 'sub_answers' obligatorio y 'summary'
        # como veredicto unificado. Requiere la verificacion V4 (que valida cada respuesta por subconsulta); sin
        # descomposicion compuesta o sin V4, el prompt no cambia.
        answer_sub_queries = (
            list(decomposition.get("sub_queries") or [])
            if (decomposition and decomposition.get("is_compound") and decomp_budget is not None and multi_event_active
                and unified and _v4.enabled())
            else []
        )
        if answer_sub_queries:
            T = dict(T, summary=SUB_SUMMARY_TEXT)
        # M10c: escenarios por rama solo con V4 (que los verifica uno a uno y garantiza que ninguna rama se omite).
        # M12c: una consulta multirregla (3+ subconsultas) ya se estructura por 'sub_answers'; sumarle escenarios
        # duplica la salida. Los escenarios quedan para consultas simples o de dos subconsultas.
        scenario_mode = (shape["type"] != "SIMPLE" and unified and _v4.enabled()
                         and len(answer_sub_queries) < SCENARIO_MAX_SUBQUERIES)
        prompt = (
            "Eres el Asistente de Decisión Arbitral (ADA) oficial de la Federación Internacional de Judo (IJF).\n"
            f"Edición normativa aplicable: {self.config['version_label']} (14 de agosto de 2026).\n\n"
            "Tu tarea es responder la consulta del usuario aplicando rigurosamente los artículos oficiales adjuntos.\n\n"
            "CONTEXTO NORMATIVO CERTIFICADO (NORMA PRIMARIA SOR 2026; única fuente decisoria y citable):\n"
            f"{full_context}\n\n"
            + (
                "CONTEXTO DOCUMENTAL COMPLEMENTARIO — INFORMATIVO Y NO DECISORIO (no es norma; no citable):\n"
                f"{supp_context}\n\n" if supp_context else ""
            )
            + (
                "CONTEXTO DOCUMENTAL OFICIAL AUXILIAR — DOCTRINA INTERPRETATIVA (nivel 2) Y REGLAMENTOS COMPLEMENTARIOS "
                "(nivel 3); aclara o complementa el SOR, no decide ni se incluye en 'citations':\n"
                f"{aux_context}\n\n" if aux_context else ""
            )
            +
            f"{T['title']}"
            "Debes responder estructuradamente devolviendo EXCLUSIVAMENTE un objeto JSON válido (sin texto antes ni después) con las siguientes claves:\n"
            "{\n"
            f"{T['summary']}"
            f"{T['normative_basis']}"
            '  "citations": ["Lista de identificadores citados, ej: SOR-2026-08-Pxxx-Sxxx"],\n'
            f"{SUB_ANSWERS_KEY_TEXT if answer_sub_queries else ''}"
            f"{T['conditions']}"
            f"{T['extended']}"
            f"{T['limitations']}"
            f"{T['answerability']}"
            '  "evidence_quotes": [{"passage_id": "SOR-2026-08-Pxxx-Sxxx", "quote": "fragmento LITERAL copiado del pasaje SOR certificado que respalda una afirmación (mínimo 6 palabras)", "supports": "afirmación respaldada"}],\n'
            f"{DOCTRINE_QUOTES_KEY_TEXT if aux_context else ''}"
            f"{SCENARIOS_KEY_TEXT if scenario_mode else ''}"
            '  "evidence_conflicts": ["Contradicciones detectadas entre pasajes certificados; lista vacía si no hay"]\n'
            "}\n\n"
            "POLÍTICA TRANSVERSAL DE RAZONAMIENTO REGLAMENTARIO:\n"
            "1. Fidelidad Normativa y Distinción en Tres Niveles: Distingue rigurosamente entre:\n"
            "   (a) Regla Expresa del SOR: mandatos, prohibiciones, tolerancias y consecuencias textualmente promulgadas en el texto oficial.\n"
            "   (b) Interpretación Normativa Sustentada: análisis inferencial derivado armónicamente de artículos del SOR, la cual DEBE identificarse expresamente como tal ('Interpretación normativa:') explicando su sustento sin presentarla como texto literal.\n"
            "   (c) Criterio Arbitral / Aspecto No Regulado Expresamente: apreciaciones de juicio sobre el tatami o supuestos fácticos no zanjados en la norma escrita; PROHIBIDO convertirlos en mandatos oficiales; deben declararse como apreciación o limitación documental.\n"
            "2. Prohibición de Invención de Reglas y Procedimientos: Prohibido inventar o deducir excepciones, artículos, fórmulas de puntuación, secuencias de evaluación, obligaciones o sanciones no respaldadas textualmente.\n"
            "3. Rigor Textual vs. Interpretación: Responde prioritariamente con lo que establece el texto oficial del SOR 2026. Si un aspecto no está regulado expresamente en los pasajes certificados, decláralo de inmediato como limitación documental en 'limitations' sin resolver contradicciones o lagunas mediante suposiciones.\n"
            "4. Prohibición de Extrapolación Automática: PROHIBIDO extrapolar sanciones, restricciones, tolerancias o autorizaciones entre categorías de edad (ej. cadetes vs. juniors/séniors), roles (tori vs. uke) o circunstancias de combate, a menos que el texto oficial lo ordene expresamente. "
            "Tipicidad de las Sanciones: una sanción corresponde solo a la conducta que reúne TODOS los elementos que el pasaje describe y dentro del ámbito que el propio pasaje fija; no la apliques por analogía a una conducta distinta, más amplia o a la que le falte alguno de esos elementos. Si ninguna disposición vigente sanciona la conducta consultada en su ámbito, decláralo así (sin sanción expresa en el SOR vigente) en lugar de aplicar la sanción de la conducta más próxima. "
            "Concurrencia y Especialidad: una disposición especial (por categoría, edad o contexto) solo desplaza o modula a una disposición general cuando regula exactamente la MISMA conducta, con los mismos elementos; si regula una conducta distinta, ambas coexisten y cada una se aplica solo a su propia conducta. Nunca presentes la sanción de una conducta distinta y menos grave prevista para una categoría como excepción o atenuante de una infracción grave general aplicable a todas las categorías; si mencionas ambas, indica expresamente que se refieren a conductas distintas.\n"
            "5. No Asunción de Hechos: No asumas hechos, intenciones ni datos fácticos que el usuario no haya especificado en su consulta. "
            "Fidelidad a Premisas Negativas: si el usuario excluye expresamente una condición o circunstancia en su consulta («sin X», «excluyendo Y», «no ocurre Z»), responde sobre el supuesto fáctico planteado: no desarrolles el escenario jurídico de la condición excluida como hipótesis principal, ni como escenario o rama propia, ni al inicio de 'summary'. Si citas la disposición del supuesto excluido, hazlo solo para delimitar que no aplica al caso planteado.\n"
            "6. Análisis Diferenciado por Escenarios: Si la situación fáctica consultada admite ramificaciones o consecuencias reglamentarias distintas según variables determinantes (acción técnica deliberada vs. accidental/fortuita; rol atacante tori vs. defensor uke; categoría cadete vs. adulto; área de combate vs. seguridad), analiza separadamente cada escenario relevante en 'summary' y 'extended_analysis' ('Escenario A: ..., Escenario B: ...').\n"
            f"{T['rule7']}"
            "8. Tratamiento de Ambigüedad Normativa o Fáctica: Si la norma no determina unívocamente la solución o la consulta carece de datos fácticos determinantes, expón las disposiciones aplicables, reconoce lo que el texto no determina e indica qué precisiones de hecho se requieren para emitir una resolución definitiva.\n"
            "9. Transparencia sobre Evidencia Insuficiente: Si los pasajes certificados no contienen la respuesta o resultan insuficientes para confirmar una regla, declara con total franqueza la limitación en 'summary' y 'limitations', sin formular dictámenes categóricos infundados.\n"
            "10. Criterios Generales de Presentación (no constituyen fuente normativa):\n"
            f"{T['rule10_spec']}"
            "   - Reglas Generales y Reglas Especiales: Si los pasajes certificados contienen una regla general y otra especial (por categoría de edad, rol tori/uke u otra circunstancia), expón cada una con su propia cita y su ámbito de aplicación, sin equipararlas ni extender una al ámbito de la otra.\n"
            "   - Fidelidad Textual: No agregues condiciones geométricas, temporales, de observación ni consecuencias que el texto certificado no establezca. Si los pasajes no resuelven la consulta, aplica la política 9.\n"
            "   - Diagramas y Cuadros: Si la consulta refiere a una plantilla de diagrama/cuadro (págs. 213-230), explica las reglas sustantivas de sorteo aplicables e indica que la geometría espacial debe consultarse en el PDF oficial.\n"
            f"{complementary_sources_rule(bool(aux_context))}"
            f"{T['rule13']}"
            f"{self._rigor_rule()}"
            f"{arbitral_guidelines(synthesis_topics)}"
            + (scenarios_prompt(shape) if scenario_mode else "")
            + (self._multi_event_methodology_prompt() if multi_event_active else "")
            + (sub_answers_prompt(answer_sub_queries) if answer_sub_queries else "")
            + "12. Language Policy: Detect the language of the user query and requested output language. "
            + ("Write the entire JSON response (summary, normative_basis, conditions_and_exceptions, extended_analysis, limitations) in fluent, precise ENGLISH using official IJF terminology (e.g. 'Hansoku-make', 'Osaekomi', 'Shido', 'Direct Hansoku-make', 'Contest Area', 'Safety Area').\n\n" if language == "en" else "Write the entire JSON response in clear, rigorous SPANISH using official IJF terminology, unless the user query explicitly demands another language.\n\n" if language == "es" else "If the query is in English, write the entire JSON response in fluent, precise ENGLISH using official IJF terminology. If the query is in Spanish, write the response in SPANISH.\n\n")
            + f"Consulta del usuario / User query: {situation_query}\n"
            + f"Consulta técnica normalizada (EN; usada para verificar la pertinencia de las citas): {search_query_en}\n"
            + "Respuesta JSON:"
        )

        # Nivel de pago: el mismo prompt con solo los primeros PAID_FALLBACK_MAX_PASSAGES pasajes (orden de
        # recuperacion), para gastar menos. Va en el contexto de ESTA consulta (ContextVar, F6).
        max_paid = _paid_fallback_max_passages()
        paid_prompt = (prompt.replace(full_context, "\n\n---\n\n".join(context_blocks[:max_paid]), 1)
                       if max_paid and len(context_blocks) > max_paid and full_context in prompt else None)
        paid_token = _PAID_PROMPT.set(paid_prompt)
        try:
            llm_res = self._call_llm(prompt)
        finally:
            _PAID_PROMPT.reset(paid_token)
        if isinstance(llm_res, tuple):
            llm_answer, llm_meta = llm_res
        else:
            llm_answer, llm_meta = llm_res, {}
        llm_meta = dict(llm_meta or {})
        llm_meta["search_query_en"] = search_query_en   # F1b: diagnostico persistido por usage_tracker

        # Consolidate token usage from translation step (if any) and analysis step
        main_usage = llm_meta.get("token_usage", {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0})
        trans_usage = getattr(self, "_last_translation_usage", {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0})
        self._last_translation_usage = {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}

        total_p = trans_usage.get("prompt_tokens", 0) + main_usage.get("prompt_tokens", 0)
        total_c = trans_usage.get("completion_tokens", 0) + main_usage.get("completion_tokens", 0)
        total_t = total_p + total_c
        query_token_usage = {
            "prompt_tokens": total_p,
            "completion_tokens": total_c,
            "total_tokens": total_t,
            "translation_tokens": trans_usage,
            "analysis_tokens": main_usage
        }
        if _v4.enabled() and llm_meta.get("successful_model") and total_t:
            # V4: desglose por modelo (el verificador puede usar otro modelo) para el calculo de coste.
            query_token_usage["by_model"] = {llm_meta["successful_model"]: {"prompt_tokens": total_p,
                                                                             "completion_tokens": total_c}}
        llm_meta["token_usage"] = query_token_usage
        lang_key = "en" if language == "en" else "es"

        multi_event_meta = dict(retrieval_res.get("multi_event") or {"enabled": False})
        if multi_event_meta.get("enabled"):
            multi_event_meta["context_budget"] = context_budget_meta
            multi_event_meta["llm_route"] = {"tier": llm_meta.get("tier"),
                                             "selected_model": llm_meta.get("successful_model")}

        def _result(status, mode_label, analysis, structured_dict, dig):
            return {
                "status": status, "query": situation_query, "mode": mode_label, "analysis": analysis,
                "structured_answer": structured_dict, "evidence": evidence, "related_passages": related,
                "engine": "ADA-RRE-v2", "rre_operating_mode": retrieval_res.get("operating_mode", "UNKNOWN"),
                "degradation_reason": retrieval_res.get("degradation_reason"),
                "source_sha256_verified": retrieval_res.get("source_sha256_verified", False),
                "certified_bundle": certified_bundle.model_dump(), "llm_meta": llm_meta,
                "token_usage": query_token_usage, "supplementary_context": supplementary_context,
                "decision_integrity": dig, "multi_event": multi_event_meta,
                "auxiliary_context": _auxiliary_payload(dig),
            }

        def _auxiliary_payload(dig):
            # M9c: contexto auxiliar entregado al modelo (sin texto) y, con V4, si quedo respaldado por cita literal.
            verified = {q.get("passage_id") for q in ((dig or {}).get("verification") or {}).get("doctrine_quotes") or []
                        if isinstance(q, dict)}
            return [dict({k: a[k] for k in ("passage_id", "aux_ref", "role", "doc_id", "authority_level",
                                             "document_title", "heading", "pages", "has_diagram")},
                         quoted=a["passage_id"] in verified)
                    for a in aux_items]

        def _unified_abstention(reason_text, dig):
            msg = (f"⚠️ **Abstención Normativa Oficial ({self.config['version_label']})**\n\n{reason_text}\n\n"
                   "*Los pasajes certificados recuperados se conservan solo como referencia de consulta; no constituyen dictamen.*")
            return _result("ABSTAIN", "Abstención (validación integral del contenido visible)", msg, {
                "summary": msg, "normative_basis": "", "citations": [], "conditions_and_exceptions": "",
                "extended_analysis": "", "limitations": reason_text, "is_structured": True,
                "answer_mode": "UNIFIED", "response_status": "ABSTAIN"}, dig)

        # Respuesta unica: solicitud de aclaracion declarada por el modelo (no es un dictamen). Solo se muestra su
        # texto si no afirma cifras ni terminos ajenos a la consulta o a sus citas literales; si no, texto generico.
        if unified and llm_answer:
            _obj = _parse_answer(llm_answer)
            if isinstance(_obj, dict) and str(_obj.get("answerability", "")).strip().upper() == "REQUIERE_ACLARACION":
                delivered_map = {p.get("passage_id"): p for p in [*evidence, *related] if p.get("passage_id")}
                ok, why = self._decision_integrity_gate().verify_clarification(
                    llm_answer, situation_query, search_query_en, delivered_map)
                text = str(_obj.get("summary") or "").strip() if ok else ""
                text = text or CLARIFY_TEXT[lang_key]
                clar = {"decision": "SOLICITAR_ACLARACION", "verified_text": ok, "detail": why,
                        "version": _dig_mod.dig_version()}
                return _result("CLARIFICATION_REQUIRED", "Solicitud de aclaración (consulta con interpretaciones normativas distintas)",
                               text, {"summary": text, "normative_basis": "", "citations": [],
                                      "conditions_and_exceptions": "", "extended_analysis": "",
                                      "limitations": CLARIFY_TEXT[lang_key], "is_structured": True,
                                      "answer_mode": "UNIFIED", "response_status": "CLARIFICATION_REQUIRED"}, clar)

        citation_repairs = quote_repairs = None
        if llm_answer and _reasm.citation_repair_enabled():
            _delivered = {p.get("passage_id"): p for p in [*evidence, *related] if p.get("passage_id")}
            _fixed, citation_repairs = _reasm.repair_citation_ids(llm_answer, _delivered,
                                                                  getattr(self.rre, "passages_by_id", {}) or {})
            if citation_repairs:
                llm_answer = _fixed
        citations_valid = self._validate_llm_citations(llm_answer, evidence, related)
        v4 = _v4.enabled() and unified
        if v4 and llm_answer and not citations_valid:
            # Respuesta negativa (los pasajes no contienen lo preguntado): puede no citar ningun pasaje. Solo se admite
            # si no cita nada ajeno a la evidencia entregada; la decide la verificacion V4.
            _o = _parse_answer(llm_answer) or {}
            _ids = set(re.findall(r"SOR-[A-Za-z0-9]+-[A-Za-z0-9]+-P\d+-S\d+", llm_answer))
            _deliv = {p.get("passage_id") for p in [*evidence, *related] if p.get("passage_id")}
            if str(_o.get("answerability", "")).strip().upper() == "EVIDENCIA_INSUFICIENTE" and _ids <= _deliv:
                citations_valid = True
            elif answer_sub_queries and isinstance(_o.get("sub_answers"), list):
                # M3: con subconsultas, las citas se validan por subconsulta en V4 (la capa 1b retira las ajenas o sin
                # cita literal); una cita invalida en una subconsulta no abstiene las demas.
                citations_valid = True
        if llm_answer and citations_valid and _reasm.quote_repair_enabled():
            _delivered = {p.get("passage_id"): p for p in [*evidence, *related] if p.get("passage_id")}
            _fixed, quote_repairs = _reasm.repair_quotes(llm_answer, _delivered, self._decision_integrity_gate())
            if quote_repairs:
                llm_answer = _fixed

        # Fase 9 - control de integridad decisoria (DIG). Una cita SOR valida (nivel A) no implica
        # pertinencia (B), suficiencia (C) ni respaldo efectivo (D). DIG aplica controles genericos y
        # conservadores; si alguno falla se abstiene. Nunca certifica entailment (D = NO_VERIFICADO).
        decision_integrity = None
        pruning_info = None
        _dig_eval = None
        if llm_answer and citations_valid:
            import decision_integrity as _dig
            extra = {}
            if _dig.FIX_DIG08_INSTRUCTIONS:
                # Texto de instrucciones = prompt sin evidencia SOR ni bloques SHADOW (DIG-08, correccion v3).
                instr = prompt.replace(full_context, " ")
                if supp_context:
                    instr = instr.replace(supp_context, " ")
                if (llm_meta.get("json_contract") or {}).get("compact_retry"):
                    instr += " " + COMPACT_RETRY_DIRECTIVE   # F3: el modelo tambien recibio esta instruccion
                extra["instruction_text"] = instr
            # Titles are delivered to the model too, so they are part of the SHADOW footprint.
            supp_texts = [f"{s.get('title') or ''} {s.get('content_text') or s.get('text') or ''}" for s in supp_results]

            def _dig_eval(answer_text):
                return self._decision_integrity_gate().evaluate(
                    answer_text, situation_query, search_query_en, evidence, related,
                    supplementary_texts=supp_texts, support_passages=aux_items, **extra)

            # Completado de la atribucion literal (ADA_EVIDENCE_COMPLETION=1): anade como citas frases LITERALES de
            # pasajes que la propia respuesta cita y que contienen cifras/terminos usados sin cita. El DIG evalua
            # despues la respuesta completada con todos sus controles (ver evidence_attribution).
            completion_info = None
            if _attr.enabled() and not v4:
                delivered_map = {p.get("passage_id"): p for p in [*evidence, *related] if p.get("passage_id")}
                completed, completion_info = _attr.complete_quotes(
                    llm_answer, delivered_map, self._decision_integrity_gate(), situation_query, search_query_en,
                    unified=unified)
                if completion_info:
                    llm_answer = completed
            if v4:
                # Verificacion V4: corrige antes de rechazar (capa determinista por cita, verificador LLM por frase,
                # excepciones como completado). Sustituye la decision del DIG; ver answer_verification.
                llm_answer, decision_integrity = _v4.verify(
                    llm_answer, situation_query, search_query_en, evidence, related, self._decision_integrity_gate(),
                    llm_call=self._call_verifier, supplementary_texts=supp_texts, instruction_text=extra.get("instruction_text", ""),
                    sub_queries=answer_sub_queries or None, support_passages=aux_items,
                    query_shape=shape if scenario_mode else None)
                _vrec = decision_integrity["verification"]
                _add_usage(query_token_usage, "verification_tokens", (_vrec.get("verifier") or {}).get("usage"),
                           (_vrec.get("verifier") or {}).get("model"))
                if _vrec.get("removed"):
                    pruning_info = {"removed": _vrec["removed"], "v4": True}
                    decision_integrity = dict(decision_integrity, pruning=pruning_info)
            else:
                decision_integrity = _dig_eval(llm_answer)
            # Respuesta unica: si el DIG solo rechaza cifras o terminos sin respaldo, se retiran las frases
            # ACCESORIAS que los contienen (nunca summary ni normative_basis) y la respuesta resultante se evalua
            # de nuevo con TODOS los controles. Si no supera la nueva evaluacion, se mantiene la abstencion.
            failed0 = set(decision_integrity.get("failed_checks") or [])
            if not v4 and unified and decision_integrity.get("decision") != "PERMITIR" and failed0 and failed0 <= PRUNABLE_CHECKS:
                cand, removed = self._decision_integrity_gate().prune_unsupported(llm_answer, situation_query, search_query_en)
                if removed and self._validate_llm_citations(cand, evidence, related):
                    re_dig = _dig_eval(cand)
                    if re_dig.get("decision") == "PERMITIR":
                        pruning_info = {"initial_failed_checks": sorted(failed0), "removed": removed}
                        llm_answer = cand
                        decision_integrity = dict(re_dig, pruning=pruning_info)
            if completion_info:
                decision_integrity = dict(decision_integrity, attribution_completion=completion_info)
            if citation_repairs or quote_repairs:
                decision_integrity = dict(decision_integrity, attribution_repairs={
                    "identificadores": citation_repairs or [], "citas": quote_repairs or []})

        # Build citation passage data for resolution
        all_passages_data = []
        for e in evidence:
            all_passages_data.append({
                "id_conocimiento": e["passage_id"],
                "source_id": "SOR-2026-08-14-ENG",
                "pdf_page_index": e["page"],
                "source_url": e["source_url"].split("#")[0]
            })
        for r in related:
            all_passages_data.append({
                "id_conocimiento": r["passage_id"],
                "source_id": "SOR-2026-08-14-ENG",
                "pdf_page_index": r["page"],
                "source_url": r["source_url"].split("#")[0]
            })

        integrity_ok = bool(decision_integrity) and decision_integrity.get("decision") == "PERMITIR"
        if not (llm_answer and citations_valid and integrity_ok):
            # AUD-03 (option A): without a generated answer whose citations validate against
            # the certified primary evidence, nothing in this system can establish that the
            # retrieved passages support the query.  The certified passages are returned only
            # for consultation; no summary, conclusion or normative citation is produced.
            if llm_answer and citations_valid and not integrity_ok:
                failed = ", ".join((decision_integrity or {}).get("failed_checks", [])) or "control no ejecutado"
                mode_label = "Abstención (control de integridad decisoria: respaldo no verificable)"
                reason_text = (
                    "La respuesta generada cita pasajes SOR certificados, pero no superó el control de integridad "
                    f"decisoria ({failed}). Una cita válida no demuestra que la evidencia respalde la respuesta."
                )
            elif llm_answer and not citations_valid:
                mode_label = "Abstención (la respuesta IA no superó la validación de citas SOR primarias)"
                reason_text = (
                    "La respuesta generada no cita al menos un pasaje SOR primario certificado entregado al modelo, "
                    "o cita identificadores, artículos o códigos ajenos a la evidencia certificada."
                )
            else:
                mode_label = "Abstención (modo local sin modelo generativo)"
                reason_text = (
                    "Sin modelo generativo disponible no es posible establecer que los pasajes recuperados "
                    "respalden la consulta."
                )
            if llm_answer and llm_meta.get("truncated"):
                # F1: diagnostico, no decision. La abstencion se mantiene; solo se explica su causa tecnica.
                reason_text += (" La respuesta del modelo se cortó al alcanzar el límite de salida de tokens "
                                f"(finish_reason={llm_meta.get('finish_reason')}); no se pudo validar completa.")
                if decision_integrity is not None and "DIG-00_JSON" in (decision_integrity.get("failed_checks") or []):
                    decision_integrity = dict(decision_integrity, failed_checks=[
                        *decision_integrity["failed_checks"], "DIG-00_TRUNCADO"])
            abstain_msg = (
                f"⚠️ **Abstención Normativa Oficial ({self.config['version_label']})**\n\n"
                f"{reason_text}\n\n"
                "*Los pasajes certificados recuperados se conservan solo como referencia de consulta; no constituyen dictamen.*"
            )
            reassembly_targets = []
            if llm_answer and not extra_related and _reasm.reassembly_enabled():
                try:
                    reassembly_targets = _reasm.reassembly_targets(
                        llm_answer, decision_integrity,
                        {p.get("passage_id"): p for p in [*evidence, *related] if p.get("passage_id")},
                        getattr(self.rre, "passages_by_id", {}) or {}, self._decision_integrity_gate())
                except Exception:
                    reassembly_targets = []
            return {
                "_reassembly_targets": reassembly_targets,
                "status": "ABSTAIN",
                "query": situation_query,
                "mode": mode_label,
                "analysis": abstain_msg,
                "structured_answer": {
                    "summary": abstain_msg,
                    "normative_basis": "",
                    "citations": [],
                    "conditions_and_exceptions": "",
                    "extended_analysis": "",
                    "limitations": reason_text,
                    "is_structured": True,
                    **({"answer_mode": "UNIFIED", "response_status": "ABSTAIN"} if unified else {}),
                },
                "evidence": evidence,
                "related_passages": related,
                "engine": "ADA-RRE-v2",
                "rre_operating_mode": retrieval_res.get("operating_mode", "UNKNOWN"),
                "degradation_reason": retrieval_res.get("degradation_reason"),
                "source_sha256_verified": retrieval_res.get("source_sha256_verified", False),
                "certified_bundle": certified_bundle.model_dump(),
                "llm_meta": llm_meta,
                "token_usage": query_token_usage,
                "supplementary_context": supplementary_context,
                "decision_integrity": decision_integrity,
                "multi_event": multi_event_meta,
                "auxiliary_context": _auxiliary_payload(decision_integrity),
            }

        # Citation validation checks identifiers, articles and codes against the certified
        # evidence.  It is NOT a semantic entailment check of the generated claims.
        succ_prov = llm_meta.get("successful_provider", "LLM")
        succ_model = llm_meta.get("successful_model", "")
        if succ_model and v4:
            _vmode = ((decision_integrity or {}).get("verification") or {}).get("mode", "LLM")
            _vdesc = ("respaldo verificado frase a frase contra los pasajes citados (V4)" if _vmode == "LLM" else
                      "respaldo literal verificado, sin entailment (V4 reducida: citas, cifras y controles del DIG)")
            mode_label = f"Síntesis Analítica IA ({succ_prov} / {succ_model}; citas SOR validadas; {_vdesc})"
            header = f"⚖️ **Síntesis Analítica IA ({succ_prov} — {succ_model})**"
        elif succ_model:
            mode_label = f"Síntesis Analítica IA ({succ_prov} / {succ_model}; citas SOR validadas; respaldo literal verificado, sin entailment)"
            header = f"⚖️ **Síntesis Analítica IA ({succ_prov} — {succ_model})**"
        else:
            mode_label = "Síntesis Analítica IA (Conectado; citas SOR validadas; respaldo literal verificado, sin entailment)"
            header = "⚖️ **Síntesis Analítica IA (Conectado; citas SOR validadas)**"
        structured = parse_structured_response(llm_answer, evidence)

        # Rigor Normativo: Validar afirmaciones, códigos de penalización y artículos contra evidencia oficial
        validator = NormativeValidator(evidence_passages=evidence, related_passages=related)
        sanitizer_findings, sanitizer_note = [], ""
        if unified:
            sanitizer_findings = validator.collect_findings(structured, fields=SANITIZER_FIELDS)
        if sanitizer_findings:
            # M17 (a): articulo del SOR vigente no entregado -> re-ensamblado dirigido (un solo intento) y revalidacion.
            _targets = []
            if not extra_related and _reasm.reassembly_enabled():
                _targets = sanitizer_article_targets(
                    sanitizer_findings, {p.get("passage_id") for p in [*evidence, *related]},
                    getattr(self.rre, "passages_by_id", {}) or {})
            if _targets:
                _res = _unified_abstention(
                    "La respuesta invocaba artículos del SOR vigente que no se habían entregado; se recuperan para "
                    "un segundo intento verificado.",
                    dict(decision_integrity or {}, final_visible_check={
                        "decision": "ABSTENER", "reason": "sanitizador_normativo", "recovery": "reensamblado_dirigido",
                        "findings": sanitizer_findings}))
                _res["_reassembly_targets"] = _targets
                return _res
            # M17 (b): todos los hallazgos son de frase -> se retiran solo esas frases y se deja nota.
            if all(f.get("prunable") for f in sanitizer_findings):
                drop = {_norm_unit(f["sentence"]) for f in sanitizer_findings}
                n_pruned = 0
                for field in SANITIZER_FIELDS:
                    new_text, k = prune_sentences(getattr(structured, field, "") or "", drop)
                    setattr(structured, field, new_text)
                    n_pruned += k
                if not (structured.summary or "").strip():
                    # M17 (c): cae la decision principal de la consulta.
                    return _unified_abstention(
                        "La decisión principal de la respuesta se apoyaba en referencias que el control normativo no "
                        "pudo certificar con los pasajes SOR entregados; no se emite dictamen.",
                        dict(decision_integrity or {}, final_visible_check={
                            "decision": "ABSTENER", "reason": "decision_nuclear_sin_respaldo",
                            "findings": sanitizer_findings}))
                _obj = _parse_answer(llm_answer)
                if isinstance(_obj, dict):
                    llm_answer = json.dumps(prune_sentences_in_obj(_obj, drop, lang_key), ensure_ascii=False)
                refs = ", ".join(dict.fromkeys(
                    (f"Art. {f['value']}" if f["kind"] == "article" else
                     "identificador de pasaje no entregado" if f["kind"] == "passage" else str(f["value"]))
                    for f in sanitizer_findings))
                sanitizer_note = SANITIZER_PRUNE_NOTE[lang_key].format(n=n_pruned, refs=refs)
                lim = (structured.limitations or "").strip()
                structured.limitations = (sanitizer_note if lim.lower().rstrip(".") in ("", "ninguna", "none")
                                          else f"{lim}\n\n{sanitizer_note}")
                decision_integrity = dict(decision_integrity or {}, sanitizer_recovery={
                    "mode": "poda_selectiva", "pruned_sentences": n_pruned, "findings": sanitizer_findings})
        limitations_before_sanitize = structured.limitations
        structured = validator.sanitize_structured_answer(structured)
        sanitizer_fired = structured.limitations != limitations_before_sanitize
        prune_note = ((V4_PRUNE_NOTE if pruning_info.get("v4") else PRUNE_NOTE)[lang_key]
                      if (unified and pruning_info) else "")
        if prune_note:
            lim = (structured.limitations or "").strip()
            structured.limitations = prune_note if lim.lower().rstrip(".") in ("", "ninguna", "none") else f"{lim}\n\n{prune_note}"

        # Build rich citation objects map for interactive PDF viewer and highlighting
        rich_citations_map = {}
        for p in evidence + related:
            pid = p.get("passage_id")
            if not pid or pid in rich_citations_map:
                continue

            exact_quote, text_snippet = self.extract_exact_quote(p, query=situation_query)

            clean_art_id = article_ref(p.get("article_id")) or p.get("title", "")   # M12b: etiqueta canonica

            rich_citations_map[pid] = {
                "passage_id": pid,
                "article_id": clean_art_id,
                "page_number": p.get("page") or p.get("pdf_page_index", 1),
                "source_url": p.get("source_url", ""),
                "exact_quote": exact_quote,
                "text_snippet": text_snippet,
                "title": p.get("title", "")
            }

        # Enrich structured.citations while preserving string IDs compatibility if already populated
        enriched_citations = []
        seen_pids = set()
        # First add citations explicitly cited in structured.citations
        raw_cits = structured.citations if isinstance(structured.citations, list) else []
        for c in raw_cits:
            if isinstance(c, str):
                match_id = re.search(r"((?:SOR-[A-Za-z0-9-]+)|(?:KUN-[A-Za-z0-9_-]+)|(?:CHK-[A-Za-z0-9_-]+))", c)
                cid = match_id.group(1) if match_id else c
            elif isinstance(c, dict):
                cid = c.get("passage_id")
            else:
                cid = None

            # AUD-04.4: only certified primary passages delivered to the model are kept.
            if cid and cid in rich_citations_map and cid not in seen_pids:
                enriched_citations.append(rich_citations_map[cid])
                seen_pids.add(cid)

        # If the 'citations' field was empty, use the primary IDs the model cited in its text
        # (never passages it did not cite).
        if not enriched_citations:
            for cid in re.findall(r"SOR-[A-Za-z0-9]+-[A-Za-z0-9]+-P\d+-S\d+", llm_answer or ""):
                if cid in rich_citations_map and cid not in seen_pids:
                    enriched_citations.append(rich_citations_map[cid])
                    seen_pids.add(cid)

        # EXPERIMENTAL (ADA_EVIDENCE_USED_ONLY): las normas de soporte son los pasajes citados en el texto visible
        # de la respuesta final, no todos los que el modelo declara en 'citations'. Sin cita en el texto: lo anterior.
        if _evidence_used_enabled():
            _used = _select_used_evidence(rich_citations_map,
                                          [getattr(structured, k, "") or "" for k in VISIBLE_FIELDS])
            if _used is not None:
                enriched_citations = _used

        structured.citations = enriched_citations

        # Apply citation formatting to all structured text components
        structured.summary = format_citations(structured.summary, all_passages_data)
        structured.normative_basis = format_citations(structured.normative_basis, all_passages_data)
        structured.conditions_and_exceptions = format_citations(structured.conditions_and_exceptions, all_passages_data)
        structured.extended_analysis = format_citations(structured.extended_analysis, all_passages_data)
        structured.limitations = format_citations(structured.limitations, all_passages_data)

        # Respuesta unica: validacion FINAL sobre el contenido que vera el usuario, despues de todas las
        # transformaciones (sanitizador normativo, nota de poda y formateo de citas). Se vuelve a ejecutar el DIG
        # completo sobre los campos visibles; si el sanitizador tuvo que neutralizar algo, no se emite dictamen.
        if unified:
            if sanitizer_fired:
                return _unified_abstention(
                    "La respuesta generada contenía referencias o afirmaciones que el control normativo no pudo "
                    "certificar con los pasajes SOR entregados; no se emite dictamen.",
                    dict(decision_integrity or {}, final_visible_check={"decision": "ABSTENER", "reason": "sanitizador_normativo",
                                                                        "findings": sanitizer_findings}))
            final_obj = dict(_parse_answer(llm_answer) or {})
            for k in VISIBLE_FIELDS:
                final_obj[k] = visible_text_for_validation(getattr(structured, k, "") or "",
                                                           system_notes=(prune_note, sanitizer_note))
            final_dig = _dig_eval(json.dumps(final_obj, ensure_ascii=False)) if _dig_eval else {"decision": "ABSTENER", "failed_checks": ["sin_dig"]}
            if v4 and _dig_eval:
                # V4: el contenido ya fue verificado frase a frase; sobre el texto visible final solo se exigen los
                # controles duros que V4 conserva del DIG (sin influencia SHADOW).
                _bad = [c["code"] for c in final_dig.get("checks", []) if c["code"] in _v4.HARD_CHECKS and not c["passed"]]
                final_dig = {"decision": "ABSTENER" if _bad else "PERMITIR", "failed_checks": _bad}
            decision_integrity = dict(decision_integrity or {}, final_visible_check={
                "decision": final_dig.get("decision"), "failed_checks": final_dig.get("failed_checks", [])},
                validated_answer=final_obj)
            if final_dig.get("decision") != "PERMITIR":
                return _unified_abstention(
                    "El contenido final de la respuesta no superó la validación integral del control de integridad "
                    f"decisoria ({', '.join(final_dig.get('failed_checks', []))}).", decision_integrity)

        # Build backward-compatible flat analysis text with Level 1 first, Level 2 details attached
        flat_analysis = structured.to_legacy_text(header=header)

        structured_dict = structured.to_dict()
        if unified:
            structured_dict.update(answer_mode="UNIFIED", response_status="SUCCESS")
        subquery_coverage = None
        if answer_sub_queries:
            # M3: respuestas por subconsulta ya verificadas (V4) y su cobertura, para la presentacion (M4).
            # Solo se exponen si V4 las verifico (hay registro de cobertura).
            subquery_coverage = ((decision_integrity or {}).get("verification") or {}).get("subquery_coverage")
            _final = _parse_answer(llm_answer) or {}
            if subquery_coverage is not None and isinstance(_final.get("sub_answers"), list):
                structured_dict["sub_answers"] = _final["sub_answers"]
                if _final.get("response_kind"):
                    structured_dict["response_kind"] = _final["response_kind"]
        if scenario_mode:
            # M10c: escenarios por rama verificados por V4 (una entrada por rama; la rama sin respaldo lo declara).
            _final = _parse_answer(llm_answer) or {}
            if ((decision_integrity or {}).get("verification") or {}).get("scenario_coverage") is not None \
                    and isinstance(_final.get("scenarios"), list):
                structured_dict["scenarios"] = _final["scenarios"]
        structured_dict["query_shape"] = shape
        return {
            "status": "SUCCESS",
            "query": situation_query,
            "mode": mode_label,
            "analysis": flat_analysis,
            "structured_answer": structured_dict,
            "evidence": evidence,
            "related_passages": related,
            "engine": "ADA-RRE-v2",
            "rre_operating_mode": retrieval_res.get("operating_mode", "UNKNOWN"),
            "degradation_reason": retrieval_res.get("degradation_reason"),
            "source_sha256_verified": retrieval_res.get("source_sha256_verified", False),
            "certified_bundle": certified_bundle.model_dump(),
            "llm_meta": llm_meta,
            "token_usage": query_token_usage,
            "supplementary_context": supplementary_context,
            "decision_integrity": decision_integrity,
            "multi_event": multi_event_meta,
            "auxiliary_context": _auxiliary_payload(decision_integrity),
            **({"subquery_coverage": subquery_coverage} if subquery_coverage is not None else {}),
        }

    # --- Deteccion y descomposicion estructural de consultas narrativas multi-evento (100% generica) ---
    _TEMPORAL_TRANSITION_RE = re.compile(
        r"\b(?:"
        r"luego|despu[eé]s(?:\s+de(?:\s+que)?)?|entonces|mientras(?:\s+tanto)?|cuando|"
        r"al\s+mismo\s+tiempo|en\s+ese\s+momento|en\s+ese\s+instante|antes\s+de(?:\s+que)?|"
        r"sin\s+embargo|pero|a\s+continuaci[oó]n|seguidamente|durante|hasta\s+que|"
        r"al\s+sonar|tras|posteriormente|finalmente|acto\s+seguido|justo\s+cuando|"
        r"then|afterwards|after|while|meanwhile|when|before|until|however|"
        r"subsequently|at\s+the\s+same\s+time|as\s+soon\s+as|immediately\s+after|next|finally"
        r")\b",
        re.IGNORECASE,
    )
    _CLAUSE_SPLIT_RE = re.compile(
        r"(?:[.!?;]\s+|\n+|,\s*(?=(?:"
        r"luego|despu[eé]s|entonces|mientras|cuando|sin\s+embargo|pero|a\s+continuaci[oó]n|"
        r"seguidamente|hasta\s+que|al\s+sonar|tras|posteriormente|finalmente|y\s+luego|y\s+despu[eé]s|"
        r"then|afterwards|after|while|meanwhile|when|before|until|however|subsequently|and\s+then|finally"
        r")\b)|\s+(?=(?:"
        r"despu[eé]s\s+de\s+que|al\s+mismo\s+tiempo|en\s+ese\s+momento|antes\s+de\s+que|"
        r"a\s+continuaci[oó]n|hasta\s+que|sin\s+embargo|al\s+sonar|acto\s+seguido|"
        r"at\s+the\s+same\s+time|as\s+soon\s+as|immediately\s+after"
        r")\b))",
        re.IGNORECASE,
    )
    _LONG_CLAUSE_SUBSPLIT_RE = re.compile(
        r"(?:,\s+|;\s+|\s+(?=(?:"
        r"pero|y\s+cuando|cuando|mientras(?:\s+tanto)?|en\s+ese\s+momento|en\s+ese\s+instante|"
        r"vuelve\s+y|sin\s+embargo|luego|despu[eé]s|entonces|finalmente|posteriormente|"
        r"but|and\s+when|when|while|meanwhile|however|then|afterwards|subsequently|finally"
        r")\b))",
        re.IGNORECASE,
    )
    _CLOSING_QUESTION_RE = re.compile(
        r"^[¿¡\s]*(?:"
        r"qu[eé]\s+(?:debe|tiene\s+que|corresponde|procede|har[ií]a|decide|decidir[aá]|establece|dice)\b|"
        r"por\s+qu[eé]\s+(?:se\s+)?(?:detiene|detienen|para|paran|interrumpe|decide|deciden)\b|"
        r"cu[aá]l\s+(?:es|ser[ií]a)\s+(?:la\s+decisi[oó]n|el\s+resultado|el\s+fallo|el\s+procedimiento)\b|"
        r"c[oó]mo\s+(?:debe|deber[ií]a)\s+(?:actuar|proceder|decidir|resolver|evaluar|sancionar|aplicar)\b|"
        r"what\s+(?:should|must|does)\s+(?:the\s+)?(?:referee|rules?)\s+(?:do|say|state)\b|"
        r"why\s+(?:did|do|does)\s+\w+"
        r"|what\s+is\s+the\s+(?:correct\s+)?(?:decision|ruling|outcome)\b|"
        r"how\s+should\s+(?:the\s+)?referee\s+(?:act|proceed|decide|rule|evaluate)\b"
        r")",
        re.IGNORECASE,
    )
    _MAGNITUDE_RE = re.compile(r"\b\d+(?:[.,:]\d+)?\b")
    _SUBSTANTIVE_WORD_RE = re.compile(r"\b[a-zA-Záéíóúüñ]{3,}\b")

    @classmethod
    def _is_closing_question_only(cls, clause: str) -> bool:
        """Identifica colas puramente interrogativas sin contenido situacional nuevo."""
        c = (clause or "").strip()
        if not c:
            return True
        if cls._CLOSING_QUESTION_RE.match(c) and len(cls._SUBSTANTIVE_WORD_RE.findall(c)) <= 9:
            return True
        return False

    @classmethod
    def _split_long_segment_adaptively(cls, segment: str, long_word_threshold: int = 22) -> list[str]:
        """Subdivide adaptativamente segmentos extensos sin puntos (texto corrido con comas o dictado por voz).

        1) Divide primero por comas y marcadores linguisticos de cambio de fase/sujeto.
        2) Si algun bloque resultante sigue superando el umbral sin signos de puntuacion (voz pura),
           aplica ventanas secuenciales equilibradas con ligero solapamiento contextual (3 palabras).
        """
        words = segment.split()
        if len(words) < long_word_threshold:
            return [segment]

        # Paso 1: corte por comas y conectores de cambio de fase/transicion
        subparts = [p.strip(" \t\r\n,.;:¿?¡!") for p in cls._LONG_CLAUSE_SUBSPLIT_RE.split(segment)]
        valid_subparts = [
            p for p in subparts
            if p and not cls._is_closing_question_only(p) and len(cls._SUBSTANTIVE_WORD_RE.findall(p)) >= 4
        ]
        # Si el corte por comas/conectores dejo fragmentos muy cortos al lado de otros, reagrupar los <4 palabras
        if len(valid_subparts) < 2:
            valid_subparts = [segment]

        # Paso 2: ventanas secuenciales equilibradas con solapamiento contextual para bloques largos sin comas
        final_chunks: list[str] = []
        for chunk in valid_subparts:
            c_words = chunk.split()
            if len(c_words) < long_word_threshold + 2:
                final_chunks.append(chunk)
                continue
            # Calcular numero de ventanas equilibradas (~14-18 palabras cada una) con solapamiento de 3 palabras
            n_windows = max(2, min(4, (len(c_words) + 14) // 16))
            overlap = 3
            step = max(8, (len(c_words) - overlap) // n_windows)
            pos = 0
            while pos < len(c_words):
                end = len(c_words) if (len(c_words) - pos) <= step + overlap + 4 else min(len(c_words), pos + step + overlap)
                win_text = " ".join(c_words[pos:end]).strip(" \t\r\n,.;:¿?¡!")
                if win_text and not cls._is_closing_question_only(win_text):
                    final_chunks.append(win_text)
                if end >= len(c_words):
                    break
                pos += step
        return final_chunks or [segment]

    @classmethod
    def _extract_situational_clauses(cls, query: str) -> list[str]:
        """Segmenta una narrativa en clausulas situacionales sustantivas usando solo estructura linguistica."""
        if not query or not isinstance(query, str):
            return []
        raw_parts = [p.strip(" \t\r\n,.;:¿?¡!") for p in cls._CLAUSE_SPLIT_RE.split(query.strip())]
        clauses: list[str] = []
        for part in raw_parts:
            if not part or cls._is_closing_question_only(part):
                continue
            words = cls._SUBSTANTIVE_WORD_RE.findall(part)
            if len(words) < 4:
                continue
            # Subdividir adaptativamente segmentos largos sin puntos (comas o dictado por voz)
            for sub in cls._split_long_segment_adaptively(part):
                if sub and not cls._is_closing_question_only(sub) and len(cls._SUBSTANTIVE_WORD_RE.findall(sub)) >= 4:
                    clauses.append(sub)
        return clauses

    @classmethod
    def _detect_multi_event_query(cls, query: str) -> dict:
        """Clasificador estructural ligero para detectar consultas narrativas multi-evento.

        No usa listas cerradas de escenarios ni reglas del SOR; evalua unicamente cantidad de
        clausulas encadenadas, conectores temporales/secuenciales, oraciones y magnitudes numericas.
        """
        if not query or not isinstance(query, str):
            return {
                "is_multi_event": False,
                "clause_count": 0,
                "sentence_count": 0,
                "temporal_connector_count": 0,
                "magnitude_count": 0,
                "word_count": 0,
                "clauses": [],
            }
        text = query.strip()
        word_count = len(re.findall(r"\b\w+\b", text))
        clauses = cls._extract_situational_clauses(text)
        clause_count = len(clauses)
        sentences = [
            s.strip() for s in re.split(r"[.!?;]\s+|\n+", text)
            if s.strip() and not cls._is_closing_question_only(s) and len(cls._SUBSTANTIVE_WORD_RE.findall(s)) >= 4
        ]
        sentence_count = len(sentences)
        temporal_connector_count = len(cls._TEMPORAL_TRANSITION_RE.findall(text))
        magnitude_count = len(cls._MAGNITUDE_RE.findall(text))

        is_multi_event = (
            word_count >= 26
            and clause_count >= 2
            and (
                clause_count >= 3
                or temporal_connector_count >= 2
                or sentence_count >= 3
                or (temporal_connector_count >= 1 and magnitude_count >= 2)
            )
        )
        return {
            "is_multi_event": is_multi_event,
            "clause_count": clause_count,
            "sentence_count": sentence_count,
            "temporal_connector_count": temporal_connector_count,
            "magnitude_count": magnitude_count,
            "word_count": word_count,
            "clauses": clauses,
        }

    @classmethod
    def _decompose_multi_event_query(cls, query: str, max_subqueries: Optional[int] = None) -> list[str]:
        """Descompone dinamicamente una consulta multi-evento en sub-consultas atomicas (2 a max_subqueries)."""
        clauses = cls._extract_situational_clauses(query)
        if len(clauses) <= 1:
            return clauses
        if max_subqueries is None:
            word_count = len(re.findall(r"\b\w+\b", (query or "")))
            max_subqueries = 5 if word_count >= 75 else 4
        if len(clauses) <= max_subqueries:
            return clauses

        # Agrupar progresivamente el par adyacente mas corto hasta ajustar al limite max_subqueries
        merged = list(clauses)
        while len(merged) > max_subqueries:
            best_i = min(range(len(merged) - 1), key=lambda i: len(merged[i]) + len(merged[i + 1]))
            merged[best_i] = f"{merged[best_i]}. {merged[best_i + 1]}"
            merged.pop(best_i + 1)
        return merged

    @staticmethod
    def _multi_event_methodology_prompt() -> str:
        """Instruccion puramente metodologica para evaluacion cronologica por estados (sin reglas ni cifras)."""
        return (
            "METODOLOGÍA OBLIGATORIA DE EVALUACIÓN SECUENCIAL POR ESTADOS (consulta multi-evento):\n"
            "- RESPUESTA DIRECTA SIN COMPRESIÓN EVASIVA ('summary'): Responde de forma directa, concreta y explícita "
            "TODAS y cada una de las preguntas formuladas por el usuario (motivo de detención/decisión y resolución final "
            "concreta), señalando sus consecuencias reglamentarias verificables. PROHIBIDO comprimir o evadir la respuesta "
            "con fórmulas genéricas como «aplicando las reglas de...», «según las disposiciones pertinentes...» o remisiones "
            "abstractas sin resolver cada punto preguntado.\n"
            "- DESGLOSE CRONOLÓGICO POR ESTADOS ('extended_analysis'): Estructura explícitamente el análisis en orden "
            "cronológico paso a paso (Estado 1, Estado 2, Estado 3, ...). En cada estado y transición verifica: "
            "(a) estado exacto del reloj reglamentario en ese instante (si el tiempo regular sigue corriendo o ya expiró) y si cada acción es una técnica iniciada antes de la señal de tiempo o una nueva acción posterior a la expiración del reloj o a una llamada de interrupción, "
            "(b) validez espacial respecto a las zonas del área de combate o seguridad, "
            "(c) continuidad técnica, interrupciones o intervención de los oficiales de mesa/supervisión, y "
            "(d) efecto acumulado en el marcador o en las sanciones hasta alcanzar la decisión final, apoyándote "
            "EXCLUSIVAMENTE en los pasajes SOR certificados entregados.\n"
            "- PROHIBICIÓN DE LIMITACIONES FICTICIAS ('limitations'): Cuando los pasajes certificados entregados contengan "
            "las reglas generales aplicables a cada evento y transición de la secuencia, aplícalas de forma armónica y "
            "completa (answerability = RESPALDADA, limitations = \"Ninguna\"). PROHIBIDO declarar limitaciones documentales "
            "solo porque el texto oficial no redacte un ejemplo idéntico literal al escenario narrado; reserva 'limitations' "
            "únicamente para aspectos que carezcan por completo de regla general aplicable en los pasajes entregados.\n"
            "- " + TEMPORAL_PRECEDENCE_RULE + "\n"
            "- Respalda cada paso decisivo y cada cifra usada con citas literales en 'evidence_quotes'.\n"
        )

    @staticmethod
    def _canonical_article_key(article_id: Any) -> str:
        raw = re.sub(r"\s+", " ", str(article_id or "").lower().strip())
        return re.sub(r"^article\s+", "", raw).strip()

    @classmethod
    def _budget_multi_event_evidence(
        cls,
        evidence: list,
        related: list,
        target_max: int = 7,
        max_related: int = 2,
    ) -> tuple[list, list]:
        """Aplica presupuesto estricto (6-7 pasajes unicos) y deduplicacion por articulo/pagina
        para consultas multi-evento sin eliminar cobertura de sub-consultas distintas."""
        cap = min(7, max(1, int(target_max)))
        kept_ev: List[dict] = []
        seen_art_page = set()
        covered_pages = set()
        kept_texts: List[str] = []

        def _item_pages(item: dict) -> set:
            pages = {
                int(s["page"]) for s in (item.get("source_spans") or [])
                if isinstance(s, dict) and s.get("page") is not None
            }
            if item.get("page") is not None:
                try:
                    pages.add(int(item["page"]))
                except (TypeError, ValueError):
                    pass
            return pages

        def _is_redundant(item: dict) -> bool:
            art_key = cls._canonical_article_key(item.get("article_id"))
            pg = item.get("page")
            if art_key and pg is not None and (art_key, str(pg)) in seen_art_page:
                return True
            raw_t = (item.get("text_original") or "").strip()
            pages = _item_pages(item)
            if raw_t and any(
                raw_t == prev or (len(raw_t) > 120 and (raw_t in prev or prev in raw_t))
                for prev in kept_texts
            ):
                return True
            if pages and pages.issubset(covered_pages):
                head_probe = raw_t[:160].strip()
                if head_probe and any(head_probe in prev for prev in kept_texts):
                    return True
            return False

        def _register(item: dict):
            art_key = cls._canonical_article_key(item.get("article_id"))
            pg = item.get("page")
            if art_key and pg is not None:
                seen_art_page.add((art_key, str(pg)))
            covered_pages.update(_item_pages(item))
            raw_t = (item.get("text_original") or "").strip()
            if raw_t:
                kept_texts.append(raw_t)

        for ev in evidence or []:
            if len(kept_ev) >= cap:
                break
            if not isinstance(ev, dict) or not ev.get("passage_id"):
                continue
            if _is_redundant(ev):
                continue
            kept_ev.append(ev)
            _register(ev)

        kept_rel: List[dict] = []
        ev_ids = {e.get("passage_id") for e in kept_ev}
        for rel in related or []:
            if len(kept_rel) >= max_related:
                break
            if not isinstance(rel, dict) or not rel.get("passage_id"):
                continue
            if rel.get("passage_id") in ev_ids or _is_redundant(rel):
                continue
            kept_rel.append(rel)
            _register(rel)

        return kept_ev, kept_rel

    _STRUCTURAL_SECTION_SPLIT_RE = re.compile(
        r"\n(?=\s*(?:"
        r"Article\s+\d+(?:\s*\.\s*\d+)*\b|"
        r"[A-Z]\d+(?:\.\d+)+\b|"
        r"\d{1,2}\.\s+(?=[A-Z“\"'(])"
        r"))"
    )
    _SUBITEM_SPLIT_RE = re.compile(r"\n(?=\s*[a-h]\)\s+)")
    _PDF_BANNER_LINE_RE = re.compile(
        r"^\s*(?:Sport and Organisation Rules of the International Judo Federation|page\s*-\s*\d+|Pictures?\s+\d+[\d\s.\-]*)\s*$",
        re.IGNORECASE,
    )

    @classmethod
    def _extract_structural_passage_window(
        cls,
        text: str,
        query: str = "",
        search_query_en: str = "",
        sub_queries: Optional[List[str]] = None,
        max_words: int = 440,
    ) -> str:
        """Extrae dinamicamente la ventana estructural centrada en las secciones/encabezados
        de un pasaje extenso (>650 palabras) que mejor coinciden con la consulta y sus sub-consultas,
        preservando titulos e incisos completos como subcadenas literales del texto original."""
        if not text or len(text.split()) <= 650:
            return text

        stop = {
            "the", "and", "for", "with", "that", "this", "from", "into", "when", "where",
            "what", "which", "who", "how", "does", "did", "can", "may", "must", "shall",
            "should", "will", "not", "are", "was", "were", "has", "have", "had", "his",
            "her", "their", "its", "one", "two", "both", "any", "all", "such", "only",
            "other", "else", "than", "then", "also", "been", "being", "about", "after",
            "before", "during", "while", "between", "under", "over", "para", "como",
            "cuando", "donde", "cual", "sobre", "entre", "hacia", "desde", "hasta",
            "pero", "porque", "este", "esta", "estos", "estas", "ese", "esa", "unos",
            "unas", "otro", "otra", "athlete", "athletes", "competitor", "competitors",
            "contest", "contests", "referee", "rule", "rules", "article", "judo",
        }

        def _query_token_set(txt: str) -> set:
            clean = (
                (txt or "").lower()
                .replace("á", "a").replace("é", "e").replace("í", "i")
                .replace("ó", "o").replace("ú", "u").replace("ñ", "n")
            )
            raw = re.findall(r"\b[a-z0-9_\-]{2,}\b", clean)
            out = set()
            for tok in raw:
                if tok in stop:
                    continue
                out.add(tok)
                if "-" in tok:
                    for part in tok.split("-"):
                        if len(part) >= 3 and part not in stop:
                            out.add(part)
                if tok in SPANISH_TO_ENGLISH_SYNONYMS:
                    for syn in SPANISH_TO_ENGLISH_SYNONYMS[tok].split():
                        if syn not in stop and len(syn) >= 2:
                            out.add(syn)
            return out

        global_q_toks = _query_token_set(f"{query} {search_query_en}")
        sub_tok_sets = [_query_token_set(sq) for sq in (sub_queries or []) if sq and sq.strip()]
        if not sub_tok_sets:
            sub_tok_sets = [global_q_toks]

        # 1. Dividir en bloques estructurales completos preservando lineas literales y numerales/incisos
        page_chunks = re.split(r"\n*--- \[PAGE BREAK:[^\]]+\] ---\n*", text.strip())
        units: List[dict] = []
        for pg_chunk in page_chunks:
            raw_lines = pg_chunk.splitlines()
            cleaned_lines = [ln for ln in raw_lines if not cls._PDF_BANNER_LINE_RE.match(ln)]
            cleaned_pg = "\n".join(cleaned_lines).strip()
            if not cleaned_pg:
                continue
            raw_secs = cls._STRUCTURAL_SECTION_SPLIT_RE.split(cleaned_pg)
            for sec in raw_secs:
                sec = sec.strip()
                if not sec:
                    continue
                if len(sec.split()) > 260:
                    sub_parts = cls._SUBITEM_SPLIT_RE.split(sec)
                    if len(sub_parts) > 1:
                        for sp in sub_parts:
                            sp = sp.strip()
                            if sp:
                                units.append({"text": sp, "words": len(sp.split())})
                        continue
                units.append({"text": sec, "words": len(sec.split())})

        if len(units) <= 1:
            return text

        # 2. Puntuar cada unidad estructural segun coincidencia con sub-consultas y encabezados
        for idx, u in enumerate(units):
            u_text = u["text"]
            first_line = u_text.splitlines()[0].lower() if u_text else ""
            u_toks = set(re.findall(r"\b[a-z0-9_\-]{2,}\b", u_text.lower())) - stop
            u_toks |= {p for t in list(u_toks) if "-" in t for p in t.split("-") if len(p) >= 3 and p not in stop}
            head_toks = set(re.findall(r"\b[a-z0-9_\-]{2,}\b", first_line)) - stop

            best_sub_score = 0.0
            for stoks in sub_tok_sets:
                if not stoks:
                    continue
                ov = stoks & u_toks
                if not ov:
                    continue
                s = sum((2.0 if len(t) >= 6 else 1.3 if t.isdigit() else 1.2) for t in ov)
                s += 1.4 * len(stoks & head_toks)
                if s > best_sub_score:
                    best_sub_score = s

            glob_ov = global_q_toks & u_toks
            glob_score = sum((1.6 if len(t) >= 6 else 1.0) for t in glob_ov)
            length_norm = min(1.8, max(1.0, math.sqrt(max(25, u["words"]) / 65.0)))
            is_title_like = bool(
                re.match(r"^(?:Article\s+\d+|[A-Z]\d+(?:\.\d+)+|\d+\s*(?:\.\s*\d+)+)\b", first_line, re.IGNORECASE)
            )
            short_penalty = 0.65 if (u["words"] < 18 and not is_title_like) else 1.0
            u["score"] = ((best_sub_score + 0.35 * glob_score) / length_norm) * short_penalty
            u["is_title"] = is_title_like
            u["idx"] = idx

        # 3. Conservar titulo inicial del articulo + top unidades sustantivas respetando max_words
        selected = set()
        used_words = 0
        if units and (units[0]["is_title"] or units[0]["words"] <= 55):
            selected.add(0)
            used_words += units[0]["words"]

        ranked = [u for u in sorted(units, key=lambda u: (-u["score"], u["idx"])) if u["idx"] not in selected]
        for rank_i, u in enumerate(ranked):
            idx = u["idx"]
            w = u["words"]
            # Garantizar siempre la unidad mejor puntuada antes de aplicar el tope de presupuesto
            if rank_i == 0 or used_words + w <= max_words:
                selected.add(idx)
                used_words += w
                if idx > 0 and (idx - 1) not in selected and units[idx - 1]["words"] <= 35:
                    if used_words + units[idx - 1]["words"] <= max_words + 40:
                        selected.add(idx - 1)
                        used_words += units[idx - 1]["words"]
            elif used_words >= max_words:
                break

        ordered = [units[i]["text"] for i in sorted(selected)]
        pruned = "\n\n".join(ordered).strip()
        return pruned if pruned else text

    def _call_verifier(self, prompt: str):
        """Llamada del verificador V4 (tarea 'verification', modelo ADA_VERIFIER_MODEL, salida JSON) por el gestor de
        3 niveles; la guardia de tokens salta Groq si el veredicto no cabe. Devuelve (texto, uso, modelo); el nivel que
        atendio queda en uso['tier']. Si ningun nivel responde se lanza LLMProviderError: answer_verification activa
        entonces el modo degradado."""
        max_out, thinking, timeout, total = verifier_budget()
        deadline = time.time() + total
        usage, attempts = {}, []
        text, meta = None, {}
        for attempt in range(2):
            left = deadline - time.time()
            if attempt and left < _MIN_CALL_SECS:
                break
            # Reintento (F4a) solo si el veredicto se corto: doble presupuesto de salida, dentro del plazo total.
            budget = max_out if attempt == 0 else min(max_out * 2, 32768)
            # Primer intento siempre (como antes): con menos de MIN_CALL_SECS de plazo total, sin plazo global y con el
            # timeout recortado a lo que queda; el gestor solo aplica el plazo si cabe una llamada.
            text, meta = self.llm_manager.generate_with_fallback(
                prompt, json_mode=True, task=_TASK_VERIFICATION, gemini_model=_v4.verifier_model(),
                deadline=deadline if left >= _MIN_CALL_SECS else None, call_timeout=min(float(timeout), max(1.0, left)),
                gemini_overrides={"max_output_tokens_override": budget, "thinking_budget_override": thinking})
            if not text:
                errs = "; ".join(f"{k}: {(v or {}).get('message', '')}" for k, v in (meta.get("errors") or {}).items())
                raise _LLMProviderError(errs or "verificador sin respuesta", error_type="TEMPORARY")
            for k, v in (meta.get("token_usage") or {}).items():
                if isinstance(v, (int, float)):
                    usage[k] = usage.get(k, 0) + v
            finish = meta.get("finish_reason")
            attempts.append({"max_output_tokens": budget, "finish_reason": finish, "tier": meta.get("tier")})
            if not _is_truncated(finish):
                break
        # F1: el veredicto truncado deja frases sin juicio (modo REDUCIDA); queda registrado en verification.verifier.
        usage["finish_reason"] = attempts[-1]["finish_reason"] if attempts else None
        usage["truncated"] = _is_truncated(usage["finish_reason"])
        usage["attempts"] = attempts
        usage["tier"] = meta.get("tier")
        usage["provider"] = meta.get("successful_provider")
        return text, usage, meta.get("model_version") or meta.get("successful_model")

    def _decision_integrity_gate(self) -> DecisionIntegrityGate:
        """Lazily built DIG gate over the primary SOR corpus loaded by the RRE (read-only)."""
        gate = getattr(self, "_dig_gate", None)
        if gate is None:
            passages = list(getattr(self.rre, "passages_by_id", {}).values()) or list(getattr(self.rre, "passages", []) or [])
            gate = DecisionIntegrityGate(passages)
            self._dig_gate = gate
        return gate

    def _preserve_clause_evidence(
        self,
        evidence: list,
        related: list,
        retrieval_res: dict,
        top_k: int = 5,
    ) -> tuple[list, list]:
        """Preserva en el contexto prioritario de ADA los pasajes con coincidencia exacta de subclausula
        (clause_hits de alta precision del RRE) respetando el limite top_k y sin truncar su texto original."""
        clause_hits = retrieval_res.get("clause_hits") or []
        if not clause_hits or top_k < 2:
            return evidence, related

        passages_by_id = getattr(self.rre, "passages_by_id", None) or {}
        if not passages_by_id:
            return evidence, related

        evidence = list(evidence)
        related = list(related)
        ev_ids = {ev.get("passage_id") for ev in evidence if isinstance(ev, dict) and ev.get("passage_id")}
        ev_texts = {(ev.get("text_original") or "").strip() for ev in evidence if isinstance(ev, dict) and (ev.get("text_original") or "").strip()}
        protected_ids = {
            h.get("passage_id") for h in clause_hits
            if isinstance(h, dict) and h.get("passage_id") and float(h.get("score") or 0.0) >= 0.28
        }

        # Promover hasta 2 coincidencias fuertes de subclausula (score >= 0.28) que hayan quedado fuera del Top-K,
        # sustituyendo las posiciones menos prioritarias de evidence (nunca #1 ni otras clausulas protegidas)
        # para respetar estrictamente len(evidence) <= top_k y evitando duplicados textuales exactos.
        promoted = 0
        for hit in clause_hits:
            if not isinstance(hit, dict):
                continue
            pid = hit.get("passage_id")
            sc = float(hit.get("score") or 0.0)
            if not pid or sc < 0.28 or pid in ev_ids or pid not in passages_by_id:
                continue
            p = passages_by_id[pid]
            raw_text = (p.get("text_original") or "").strip()
            if not raw_text:
                continue
            if any(
                raw_text == prev or (len(raw_text) > 100 and (raw_text in prev or prev in raw_text))
                for prev in ev_texts
            ):
                continue
            page = p.get("pdf_page_index")
            src_url = f"{p.get('source_url', '')}#page={page}"
            rec = {
                "passage_id": pid,
                "title": p.get("heading_path", [""])[0] if p.get("heading_path") else f"Articulo {p.get('article_id')}",
                "article_id": p.get("article_id"),
                "page": page,
                "score": round(sc, 4),
                "source_url": src_url,
                "text_original": raw_text,
                "is_seed": True,
                "is_stitched": False,
                "clause_preserved": True,
                "source_spans": [{"kun": pid, "page": page, "url": src_url}],
            }
            if len(evidence) >= top_k:
                victim_idx = next(
                    (
                        j for j in range(len(evidence) - 1, 0, -1)
                        if evidence[j].get("passage_id") not in protected_ids
                    ),
                    None,
                )
                if victim_idx is None:
                    break
                ev_ids.discard(evidence[victim_idx].get("passage_id"))
                evidence.pop(victim_idx)
            # Si ya venia como relacionado, retirarlo de related para evitar duplicidad en el prompt
            related = [r for r in related if r.get("passage_id") != pid]
            evidence.append(rec)
            ev_ids.add(pid)
            ev_texts.add(raw_text)
            protected_ids.add(pid)
            promoted += 1
            if promoted >= 2:
                break

        return evidence, related

    @staticmethod
    def _filter_certified_evidence(evidence: list, related: list, supplementary: list, bundle: EvidenceBundle) -> tuple[list, list, list]:
        """Keep only retrieved items that are present in the applicable bundle lane."""
        primary_ids = {item.evidence_id for item in bundle.primary_normative_evidence}
        interpretive_ids = {item.evidence_id for item in bundle.interpretive_evidence}
        certified_evidence = [ev for ev in evidence if ev.get("passage_id") in primary_ids]
        certified_related = [rel for rel in related if rel.get("passage_id") in primary_ids]
        certified_supplementary = [
            item for item in supplementary
            if (item.get("chunk_id") or item.get("passage_id") or item.get("document_id"))
            in interpretive_ids
        ]
        return certified_evidence, certified_related, certified_supplementary

    def _validate_llm_citations(self, answer: str | None, evidence: list, related: list) -> bool:
        """Accept generated analysis only when it cites at least one certified primary SOR passage
        delivered to the model, cites nothing outside the delivered evidence, and does not introduce
        articles or penalty codes absent from that evidence.

        Limitation: this validates identifiers and references only. It does not verify that the
        cited passages semantically support the generated claims (no entailment check)."""
        if not isinstance(answer, str) or not answer.strip():
            return False

        # Certified primary SOR passages that were delivered to the model (direct + related,
        # both already filtered through the EvidenceBundle primary lane).
        primary_ids = {
            item.get("passage_id")
            for item in [*evidence, *related]
            if isinstance(item, dict) and item.get("passage_id")
        }

        # AUD-04.4: supplementary chunk IDs and document IDs are never valid normative citations.
        allowed_ids = set(primary_ids)

        # Detect SOR, KUN and CHK identifiers; any identifier outside allowed_ids rejects the answer.
        raw_found = re.findall(r"(?:SOR-[A-Za-z0-9]+-[A-Za-z0-9]+-P\d+-S\d+|KUN-[A-Za-z0-9_-]+|CHK-[A-Za-z0-9_-]+)", answer)
        cited_ids = set(raw_found)
        # AUD-03: at least one certified primary SOR passage delivered to the model must be cited.
        # An answer without citations, or citing only supplementary material, is rejected.
        if not (cited_ids & primary_ids):
            return False
        # Every cited identifier must belong to the evidence delivered to the model.
        if not all(citation in allowed_ids for citation in cited_ids):
            return False

        # Reference check (lexical): articles and penalty codes must appear in the delivered evidence.
        validator = NormativeValidator(evidence_passages=evidence, related_passages=related)
        res = validator.validate_text(answer)
        if res.hallucinated_codes or res.hallucinated_articles:
            return False

        return True

    @staticmethod
    def extract_exact_quote(passage: dict, query: Optional[str] = None) -> tuple[str, str]:
        """Extrae una frase representativa (exact_quote) y un fragmento de texto (text_snippet)
        adaptado al subartículo específico y a las reglas relevantes dentro de pasajes densos o multisección.
        Elimina la dependencia de repetición accidental de palabras y aplica correspondencias léxicas
        multilingües robustas (español/inglés, ej. color/colour, dimensiones/tatami, roles tori/uke).
        """
        text_orig = passage.get("text_original", "").strip()
        lines = [l.strip() for l in text_orig.splitlines() if l.strip()]
        content_lines = [l for l in lines if not l.startswith("Sport and Organisation") and not l.startswith("page -")]
        if not content_lines:
            content_lines = lines

        # Localizar el bloque específico del artículo dentro de la página física si hay múltiples apartados
        art_id = str(passage.get("article_id") or "").strip()
        start_idx = 0
        if art_id and art_id != "GENERAL":
            clean_art = re.sub(r"[^a-zA-Z0-9]", "", art_id).lower()
            for i, line in enumerate(content_lines):
                clean_line = re.sub(r"[^a-zA-Z0-9]", "", line).lower()
                if clean_art in clean_line:
                    start_idx = i
                    break

        target_lines = content_lines[start_idx:]

        # Si la primera línea es el título/código del artículo, omitirla para trabajar con el contenido
        if len(target_lines) > 1 and (
            re.match(r"^[A-Z0-9]+(?:\.[0-9]+)*", target_lines[0]) or
            target_lines[0].lower().startswith("article") or
            target_lines[0].lower().startswith("section")
        ):
            substantive_lines = target_lines[1:]
        else:
            substantive_lines = target_lines

        full_text = "\n".join(substantive_lines)
        prot = re.sub(r"[\r\n]+[•·\-\*]\s*", r"\n___BULLET___ ", full_text)
        blocks = prot.split("\n___BULLET___ ")

        sentences = []
        for b in blocks:
            b_clean = re.sub(r"\s+", " ", b).strip()
            if not b_clean:
                continue
            s = re.sub(r"(\b\d{1,3})\.\s+", r"\1___DOT___ ", b_clean)
            s = re.sub(r"\b(e\.g|i\.e|eg|vs|art|sec|p|pag)\.\s+", r"\1___DOT___ ", s, flags=re.IGNORECASE)
            s = re.sub(r"Ippon!\s+Sore-Made!", "Ippon___EXCL___ Sore-Made!", s)
            s = re.sub(r"(![\"”»\']|\! Sore-Made[\"”»\']?|\.[\"”»\'])\s+(?=[A-Z0-9])", r"\1___SENT_END___ ", s)
            s = re.sub(r"([.!?])\s+(?=[A-Z0-9])", r"\1___SENT_END___ ", s)
            parts = [re.sub(r"___EXCL___", "!", re.sub(r"___DOT___", ".", p)).strip() for p in s.split("___SENT_END___ ") if p.strip()]
            sentences.extend(parts)

        if not sentences:
            sentences = [full_text]

        chosen_sentence = sentences[0]
        if query:
            clean_q = query.lower()
            clean_q = clean_q.replace("á", "a").replace("é", "e").replace("í", "i").replace("ó", "o").replace("ú", "u").replace("ñ", "n")
            q_words = set(re.findall(r"\b[a-zA-Z0-9_\-]{3,}\b", clean_q))

            expanded = set(q_words)
            for w in q_words:
                if w in ADA_SYNONYM_EXPANSIONS:
                    expanded.update(ADA_SYNONYM_EXPANSIONS[w])

            requires_tori = "tori" in q_words or "lanzar" in q_words or "lanzamiento" in q_words or "proyectar" in q_words
            requires_uke = "uke" in q_words or "defiende" in q_words or "defensa" in q_words or "puente" in q_words or "bridge" in q_words
            query_asks_exception = bool({
                "excepcion", "excepción", "exception", "penalty", "penalise",
                "penalised", "no score", "no se otorga", "landing", "aterriza",
                "aterrizaje", "escape", "endanger"
            } & expanded)

            best_score = -1
            for s in sentences:
                s_clean = s.lower()
                s_clean = re.sub(r"^[0-9]{1,3}\.\s*", "", s_clean)
                s_words = set(re.findall(r"\b[a-zA-Z0-9_\-]{3,}\b", s_clean))
                # Intersección única de conceptos (evita inflación por palabras repetidas accidentalmente)
                hits = len(s_words.intersection(expanded))

                # Bonificaciones por sintagmas exactos normativos
                for p in [
                    "8 m x 8 m", "10 m x 10 m", "white: snow white", "pantone", "uniform colour",
                    "beyond the limit of the safety area", "ippon! sore-made!",
                    "failing to return immediately to the starting position", "controlled by sokuteiki",
                    "voluntarily makes a bridge", "bridge (head and one foot or both feet"
                ]:
                    if p in s_clean:
                        hits += 3

                if "no score or penalty" in s_clean and query_asks_exception:
                    hits += 3

                if {"criteria", "criterion", "element", "elements", "criterio", "criterios", "elementos", "elemento", "requisitos"} & expanded:
                    if "four criteria for ippon" in s_clean or "four criteria" in s_clean:
                        hits += 5
                    elif "ippon will be given when" in s_clean:
                        hits += 4

                has_seoi = bool({"reverse", "seoi-nage", "seoinage", "seoi"} & expanded)
                requires_head = bool({"head", "cabeza", "cuello", "neck"} & expanded)
                requires_ethics = bool({"insulto", "insultos", "insulta", "agrede", "agresion", "agresión", "derogatory", "remark", "remarks", "spirit", "antideportiva"} & expanded)

                if has_seoi and ("reverse seoi-nage" in s_clean or "reverse seoinage" in s_clean):
                    hits += 10
                elif has_seoi and "seoi-nage" in s_clean:
                    hits += 6

                if requires_ethics:
                    if "derogatory" in s_clean or "unnecessary calls" in s_clean:
                        hits += 10
                    elif "spirit of judo" in s_clean:
                        hits += 8
                    elif "deliberate action" in s_clean:
                        hits += 7

                if requires_head and requires_tori and ("throw as tori" in s_clean or "head diving" in s_clean):
                    hits += 6
                elif not requires_head and requires_tori and "tori" in s_words:
                    hits += 2

                if requires_head and requires_uke and ("defend as uke" in s_clean or "voluntarily makes a bridge" in s_clean):
                    hits += 6
                elif not requires_head and requires_uke and "uke" in s_words:
                    hits += 2

                if hits > best_score:
                    best_score = hits
                    chosen_sentence = s

        clean_sent = re.sub(r"\[PAGE BREAK:[^\]]+\]\s*(?:---\s*)?", "", chosen_sentence).strip()
        clean_sent = re.sub(r"^[\s\-•·\*]+", "", clean_sent).strip()
        clean_sent = re.sub(r"^(?:pictures?|figures?|table|note:?)\s*[0-9\.\-\s]+", "", clean_sent, flags=re.IGNORECASE).strip()
        clean_sent = re.sub(r"^[\s\-•·\*]+", "", clean_sent).strip()
        clean_sent = re.sub(r"^[0-9]{1,3}\.\s*", "", clean_sent).strip()

        words = clean_sent.split()
        exact_quote = " ".join(words[:14]) if words else (passage.get("title") or "")
        if len(clean_sent) <= 350:
            text_snippet = clean_sent
        else:
            text_snippet = clean_sent[:347].rsplit(" ", 1)[0] + "..."
        return exact_quote, text_snippet
