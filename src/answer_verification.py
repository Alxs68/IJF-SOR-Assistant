"""Verificacion de respuestas V4 (ADA_VERIFICATION_V4=1; desactivada por defecto).

Sustituye la DECISION bloqueante del DIG (una sola falla -> abstencion de toda la respuesta) por una verificacion
que CORRIGE antes de rechazar. Diseno: docs/audits/DISENO_VERIFICACION_RESPUESTAS_2026-11-18.md. Todas las reglas son
genericas: no hay condiciones por consulta, articulo, pagina ni identificador.

Capa 1 (determinista, por cita y por frase):
  - una cita corta (< MIN_QUOTE_WORDS) se amplia a su renglon completo del pasaje (fila de tabla, elemento de lista);
  - una cita es valida si es literal de un pasaje SOR ENTREGADO (las de SHADOW no lo son);
  - un pasaje citado sin cita valida se retira: se quita su identificador y las frases que solo se apoyaban en el;
  - una frase con una cifra afirmada que no figura en los pasajes citados (ni en la consulta) se retira.
  - capa 1d (ADA_REFERENCE_CHECK=shadow; desactivada por defecto): integridad de las referencias normativas
    (src/reference_integrity.py). SOLO REGISTRO en registro['verification']['references']: no modifica la respuesta,
    ni la decision, ni el verificador LLM. Separada de la capa 1c (cifras, DIG-06): no reutiliza ni altera su logica.
Capa 2 (verificador LLM, una llamada): pertinencia de cada cita, respaldo de cada frase CONTRA LOS PASAJES CITADOS
  (condiciones invertidas, cifras, alcance) y si la respuesta contesta la pregunta. Se retiran las citas no
  pertinentes y las frases sin respaldo.
Capa 3 (completado): las oraciones con excepcion de la misma unidad derivada que la capa 2 juzga pertinentes se
  ANADEN a 'conditions_and_exceptions' con su cita literal; nunca provocan abstencion (sustituye a DIG-09).
Respuestas negativas: una respuesta EVIDENCIA_INSUFICIENTE se emite si solo declara lo que los pasajes no contienen
  (sin cifras) y el verificador la considera respaldada.
Controles duros que se conservan del DIG: respuesta JSON y ausencia de influencia SHADOW (DIG-04, DIG-08).
Respaldo de nivel 2-3 (M9c, support_passages): los padres de la Guia Explicativa (nivel 2) y de los reglamentos
  complementarios (nivel 3) del manifiesto entregados al modelo son documentos oficiales, no SHADOW. Sus citas
  literales ('doctrine_quotes') se validan como las del SOR y respaldan frases ante el verificador; sus palabras y
  cifras no cuentan como huella SHADOW (DIG-08). El SOR sigue siendo obligatorio: sin cita SOR pertinente no hay
  respuesta ('sin_cita_pertinente').
Puntuacion residual (M9c): al final se normalizan los signos que dejan las reparaciones de citas (",,." -> ".",
  "regido por y." -> "regido.").
Subconsultas (M3, sub_queries con 2+ ids): cada 'sub_answers[i].answer' pasa por las MISMAS capas (1b, 1c, 2) contra
  la union deduplicada de pasajes entregados. Una subconsulta sin frases respaldadas o sin cita pertinente queda
  SIN_RESPALDO y las demas se responden: la falta de respaldo de una parte nunca abstiene toda la consulta. Se
  registra 'subquery_coverage'. M5: si sus frases se retiran pero el resumen verificado las respalda con un pasaje
  que la recuperacion asigno a esa subconsulta (matched_sub_ids), toma esas frases del resumen
  (cobertura 'source': 'resumen_verificado'); las declaradas SIN_RESPALDO por el modelo u omitidas no cambian. Siguen abstiendo toda la respuesta: JSON invalido, DIG-04/DIG-08 y el modo reducido
  (sin verificador LLM decide el DIG completo, como antes).
Modo degradado (sin verificador LLM): capa 1 y despues DECIDE EL DIG COMPLETO sobre la respuesta ya corregida
  (comportamiento conservador: sin verificacion semantica no se relaja ningun control); se marca 'REDUCIDA'.
  Una primera version usaba solo similitud semantica (coseno >= 0,45) y emitia respuestas de otro tema que el DIG
  rechazaba (pruebas adversariales, 2026-11-18); por eso se sustituyo.
"""
import json
import os
import re
import time

import decision_integrity as D

FIELDS = ("summary", "normative_basis", "conditions_and_exceptions", "extended_analysis", "limitations")
CLAIM_FIELDS = ("summary", "normative_basis", "conditions_and_exceptions", "extended_analysis")
PLACEHOLDERS = {"", "no aplica", "not applicable", "n/a", "ninguna", "none", "nenhuma", "não se aplica", "nao se aplica"}
HARD_CHECKS = ("DIG-04_CITA_NO_SHADOW", "DIG-08_SIN_INFLUENCIA_SHADOW")
SUB_PREFIX = "sub_answers."          # campo virtual de cada respuesta por subconsulta durante la verificacion
SUB_VERDICTS = ("SI", "NO", "CONDICIONAL", "SIN_RESPALDO")
NO_SUPPORT_TEXT = {
    "es": "Los pasajes del SOR entregados no contienen respaldo suficiente para responder esta subconsulta.",
    "en": "The SOR passages provided do not contain enough support to answer this sub-question.",
}
ALL_UNSUPPORTED_TEXT = {
    "es": "Los pasajes del SOR entregados no contienen respaldo suficiente para responder ninguna de las subconsultas.",
    "en": "The SOR passages provided do not contain enough support to answer any of the sub-questions.",
}
PARTIAL_SCOPE_TEXT = {
    "es": "Parte de la consulta no tiene respaldo en los pasajes del SOR entregados: ver el desglose por subconsulta.",
    "en": "Part of the question has no support in the SOR passages provided: see the breakdown by sub-question.",
}
# H5: conectores que enlazan con la frase anterior. Si la verificacion retira esa frase, quedan colgando al inicio.
# Solo con coma detras, para no tocar usos que no son de enlace ("Despues del mate...").
_DANGLING_LEAD = re.compile(
    r"^\s*(?:a\s+continuaci[oó]n|adem[aá]s|asimismo|por\s+(?:lo\s+)?tanto|por\s+consiguiente|en\s+consecuencia|"
    r"sin\s+embargo|no\s+obstante|por\s+otr[oa]\s+(?:lado|parte)|en\s+cambio|igualmente|de\s+igual\s+modo|"
    r"del\s+mismo\s+modo|en\s+(?:ese|este|tal)\s+caso|por\s+ello|por\s+eso|entonces|luego|posteriormente|"
    r"despu[eé]s|then|next|furthermore|moreover|additionally|in\s+addition|therefore|thus|hence|consequently|"
    r"however|nevertheless|in\s+(?:that|this)\s+case|afterwards|subsequently|as\s+a\s+result)\s*,\s*",
    re.IGNORECASE)
_DANGLING_TAIL = re.compile(r"[\s,;:]+$")
# H5: polaridad de una frase del resumen frente al veredicto NO de su subconsulta ("si" sin tilde es condicional).
_NEGATION = re.compile(r"\b(?:no|nunca|jam[aá]s|ni|prohibid[oa]s?|not|never|cannot|can't|prohibited|forbidden|"
                       r"neither|nor)\b", re.IGNORECASE)
_ABSOLUTE_YES = re.compile(r"(?:^|[\s¿¡(«\"])(?:sí|siempre|est[aá]\s+permitid[oa]|se\s+permite|es\s+v[aá]lid[oa]|"
                           r"yes|always|is\s+(?:allowed|permitted|valid))\b", re.IGNORECASE)
MAX_EXCEPTIONS = 6
# M9c: niveles de autoridad del manifiesto aceptados como respaldo literal no decisorio (SOR = nivel 1).
SUPPORT_AUTHORITY_LEVELS = (2, 3)
# M9c: puntuacion residual tras retirar identificadores (",,." / ", ;." / "por y.").
_PUNCT_RUN = re.compile(r"\s*[,;:](?:\s*[,;:])*\s*(?=[.!?](?:\s|$|\)|\]))")
_PUNCT_DUP = re.compile(r"([,;])(?:\s*[,;])+")
_SPACE_BEFORE = re.compile(r"[ \t]+([,;:!?]|\.(?!\.))")
_DANGLING_LINK = re.compile(
    r"\s+(?:(?:por|de|del|en|seg[uú]n|con|conforme\s+a|under|by|per|of|pursuant\s+to)\s+)?(?:y|e|o|u|and|or)"
    r"(?=\s*[.;!?](?:\s|$))|\s+(?:por|de|del|en|seg[uú]n|con|conforme\s+a|under|by|per|of|pursuant\s+to)"
    r"(?=\s*[.;!?](?:\s|$))", re.IGNORECASE)


def tidy_punctuation(text):
    """Normaliza los signos sueltos que deja retirar un identificador: ",,." -> ".", "[A], ;." -> "[A].",
    ",," -> ",", espacio antes de signo, y conjuncion o preposicion colgando ante el punto ("regido por y." ->
    "regido."). No toca puntos suspensivos, cifras ni URL."""
    s = str(text or "")
    if not s.strip():
        return s
    out = _PUNCT_RUN.sub("", s)
    out = _PUNCT_DUP.sub(r"\1", out)
    out = _DANGLING_LINK.sub("", out)
    out = _SPACE_BEFORE.sub(r"\1", out)
    return re.sub(r"[ \t]{2,}", " ", out).strip()


def _tidy_fields(obj, fields, rec):
    """M9c: aplica tidy_punctuation a los campos visibles y registra cuales cambiaron."""
    for field in fields:
        val = obj.get(field)
        if isinstance(val, str) and val.strip():
            clean = tidy_punctuation(val)
            if clean != val.strip():
                obj[field] = clean
                rec.setdefault("punctuation_tidied", []).append(field)


def support_map(support_passages):
    """Pasajes de nivel 2-3 aceptados como respaldo: {passage_id: pasaje} (passage_id o chunk_id, text_original)."""
    out = {}
    for p in support_passages or ():
        if not isinstance(p, dict):
            continue
        pid = p.get("passage_id") or p.get("chunk_id")
        try:
            level = int(p.get("authority_level") or 0)
        except (TypeError, ValueError):
            continue
        text = p.get("text_original") or p.get("text") or ""
        if pid and text.strip() and level in SUPPORT_AUTHORITY_LEVELS and not D.SOR_ID.fullmatch(str(pid)):
            out[pid] = dict(p, passage_id=pid, text_original=text)
    return out


def _support_quotes(obj, support, gate, rec):
    """Citas literales de pasajes de nivel 2-3 ('doctrine_quotes', o mal colocadas en 'evidence_quotes'): las
    validas se conservan (ampliadas como las del SOR); las demas se retiran y se registran."""
    raw = [q for q in obj.get("doctrine_quotes") or [] if isinstance(q, dict)]
    raw += [q for q in obj.get("evidence_quotes") or [] if isinstance(q, dict) and q.get("passage_id") in support]
    if isinstance(obj.get("evidence_quotes"), list):
        obj["evidence_quotes"] = [q for q in obj["evidence_quotes"]
                                  if not (isinstance(q, dict) and q.get("passage_id") in support)]
    kept, seen = [], set()
    for q in raw:
        pid = q.get("passage_id") or q.get("chunk_id")
        passage = support.get(pid)
        if passage is None:
            rec.setdefault("doctrine_quotes_removed", []).append({"passage_id": pid, "reason": "no_entregado"})
            continue
        text, _exp = expand_short_quote(str(q.get("quote") or ""), passage, gate)
        key = (pid, D.norm(text))
        if key in seen:
            continue
        if not _quote_valid(text, passage, gate):
            rec.setdefault("doctrine_quotes_removed", []).append({"passage_id": pid, "reason": "no_literal"})
            continue
        seen.add(key)
        kept.append({"passage_id": pid, "quote": text, "supports": q.get("supports") or "",
                     "authority_level": passage.get("authority_level"), "doc_id": passage.get("doc_id")})
    obj["doctrine_quotes"] = kept
    rec["doctrine_quotes"] = kept
    return kept
DEFAULT_VERIFIER_MODEL = "gemini-flash-latest"
# Nombre del documento con su edicion ("SOR 2026", "Sport and Organisation Rules 2026"): es una referencia, no una
# cifra afirmada (igual que los identificadores de cita).
_DOC_NAME = re.compile(r"\b(?:SOR|Sport\s+and\s+Organi[sz]ation\s+Rules)(?:[\s\-]+\(?20\d{2}(?:[\-/.]\d{1,2})?\)?)?",
                       re.IGNORECASE)
# F4b: la edicion del documento ("edicion 2026-08", "version 2026-08") es una referencia, no una cifra afirmada.
_EDITION = re.compile(r"\b(?:edici[oó]n|edition|versi[oó]n|version)\s+\(?20\d{2}(?:[\-/.]\d{1,2})?\)?", re.IGNORECASE)
# F4b: localizadores normativos que la regla de referencias del DIG (DIG06_REFS) no cubre: parrafo, punto, inciso,
# numeral, subapartado, anexo y apendice con letra ("Apendice D.2"). Solo con DIG06_REFS activo, como esa regla.
_EXTRA_REF = re.compile(
    r"\b(?:p[aá]rrafos?|paragraphs?|puntos?|points?|incisos?|numeral(?:es)?|subapartados?|subsections?|anexos?|"
    r"annex(?:es)?|ap[eé]ndices?|appendix|appendices)\b\.?\s*[A-Z]?\.?\d+(?:\.\d+)*"
    r"(?:\s*(?:-|–|y|and|,|/)\s*[A-Z]?\.?\d+(?:\.\d+)*)*", re.IGNORECASE)
# F4b: cifras que el usuario escribio con letra en su consulta ("dos shidos") cuentan como cifras de la consulta, igual
# que las escritas con digitos. Solo cardinales 2-10 (uno/una/one son articulos o indefinidos; los ordinales son
# ambiguos: "segundo").
_WORD_NUMBERS = {"dos": "2", "tres": "3", "cuatro": "4", "cinco": "5", "seis": "6", "siete": "7", "ocho": "8",
                 "nueve": "9", "diez": "10", "two": "2", "three": "3", "four": "4", "five": "5", "six": "6",
                 "seven": "7", "eight": "8", "nine": "9", "ten": "10"}

PROMPT = """You are a strict verifier for a judo rules assistant (IJF Sport and Organisation Rules, SOR 2026).
You receive a user QUESTION, the full text of the SOR PASSAGES cited by an answer, numbered literal QUOTES taken from them, numbered candidate EXCEPTIONS (sentences near the quotes) and the numbered SENTENCES of the ANSWER (the answer may be in Spanish, Portuguese or English; the SOR is in English).

Judge ONLY with the passages. Do not use outside knowledge.{support_note} Article or page numbers mentioned in the answer are references, not facts: ignore them.
1. For each quote: "pertinent" = true if the quote states a rule that helps answer the QUESTION (same subject matter as what is asked), false otherwise.
2. For each sentence: "supported" = true if every fact in it (numbers, durations, sanctions, conditions, who/what/when) is stated or directly implied by the PASSAGES; false if any element is missing from, or contradicts, the passages (pay special attention to inverted conditions, wrong numbers, wrong scope such as a rule for one category or event generalised to all). A sentence saying that the passages do not contain some information counts as supported. List the unsupported elements.
3. For each exception: "relevant" = true only if it limits or changes the answer to THIS question.
4. "answers_question" = true if the answer as a whole addresses what the QUESTION asks (stating that the passages do not contain the requested information also counts).

Return ONLY JSON: {{"quotes":[{{"n":1,"pertinent":true}}],"sentences":[{{"n":1,"supported":true,"unsupported":""}}],"exceptions":[{{"n":1,"relevant":false}}],"answers_question":true}}

QUESTION: {question}

PASSAGES:
{passages}

QUOTES:
{quotes}

EXCEPTIONS:
{exceptions}

ANSWER SENTENCES:
{sentences}
"""


def enabled():
    return os.environ.get("ADA_VERIFICATION_V4", "").strip() == "1"


# Capa 1d: unico modo implementado. Cualquier otro valor (incluido '1') deja la capa desactivada.
REFERENCE_CHECK_MODES = ("shadow",)
# Campos de cada resultado que se registran: identificadores, etiquetas y veredicto; nunca el texto de la frase.
REFERENCE_LOG_FIELDS = ("referencia", "etiqueta", "tipo", "pasajes_citados", "veredicto", "motivo", "confianza",
                        "accion_recomendada", "ubicacion_en_corpus", "veredicto_con_citas_respuesta")


def reference_check_mode():
    """ADA_REFERENCE_CHECK: 'shadow' -> 'shadow'; ausente, vacia o cualquier otro valor -> None (desactivada)."""
    mode = os.environ.get("ADA_REFERENCE_CHECK", "").strip().lower()
    return mode if mode in REFERENCE_CHECK_MODES else None


def reference_shadow(obj):
    """Capa 1d en modo shadow: valida las referencias normativas de cada frase y devuelve SOLO un registro.

    No recibe ni devuelve la respuesta: lee los campos de 'obj' y nunca los escribe. Cualquier excepcion del modulo
    se registra y no interrumpe la verificacion."""
    t0 = time.perf_counter()
    log = {"mode": "shadow", "sentences": 0, "findings": [], "counts": {}}
    try:
        import reference_integrity as R   # importacion diferida: con la capa desactivada el modulo no se carga
        answer_ids = sorted(set(D.SOR_ID.findall(" ".join(str(obj.get(f) or "") for f in FIELDS))))
        for field in FIELDS:
            for n, unit in enumerate(_units(obj.get(field)), 1):
                log["sentences"] += 1
                for v in R.check(unit, None, answer_ids):
                    log["findings"].append({"field": field, "n": n, **{k: v.get(k) for k in REFERENCE_LOG_FIELDS}})
                    log["counts"][v.get("veredicto")] = log["counts"].get(v.get("veredicto"), 0) + 1
    except Exception as e:  # noqa: BLE001 - la capa shadow nunca interrumpe la verificacion
        log["error"] = re.sub(r"key=[^&\s'\"]+", "key=REDACTED", f"{type(e).__name__}: {e}")[:200]
    log["secs"] = round(time.perf_counter() - t0, 4)
    return log


def verifier_model():
    return os.environ.get("ADA_VERIFIER_MODEL", "").strip() or DEFAULT_VERIFIER_MODEL


def _placeholder(text):
    return str(text or "").strip().strip(".").strip().lower() in PLACEHOLDERS


def _units(text):
    return [] if _placeholder(text) else (D.prune_units(str(text)) or [str(text)])


def _strip_dangling(text):
    """H5: quita el conector inicial que enlazaba con una frase retirada y la puntuacion de enlace del final."""
    s = str(text or "").strip()
    out = _DANGLING_LEAD.sub("", s, count=1)
    if out != s and out:
        out = out[0].upper() + out[1:]
    if _DANGLING_TAIL.search(out):
        out = _DANGLING_TAIL.sub("", out) + "."
    return out


def _strip_pruned_fields(obj, fields, rec):
    """H5: limpia los conectores colgantes solo en los campos de los que la verificacion retiro alguna frase."""
    pruned = {r.get("field") for r in rec["removed"]}
    for field in fields:
        if field in pruned and _units(obj.get(field)):
            clean = _strip_dangling(obj.get(field))
            if clean != str(obj.get(field)).strip():
                obj[field] = clean
                rec.setdefault("connectors_stripped", []).append(field)


def _unit_sub(unit, pertinent_pids, pid_subs):
    """Subconsulta a la que pertenece una frase del resumen: la unica a la que la recuperacion asigno todos los
    pasajes que cita con cita pertinente. None si no cita ninguno o si cubre varias."""
    subs = set()
    for p in D.SOR_ID.findall(unit):
        if p in pertinent_pids:
            subs |= set(pid_subs.get(p, ()))
    return next(iter(subs)) if len(subs) == 1 else None


def _summary_coherence(obj, coverage, pertinent_pids, pid_subs, removed):
    """H5: el resumen no puede afirmar lo que niega el desglose. Retira del resumen la frase que pertenece solo a
    una subconsulta y la contradice: afirmacion absoluta frente a un veredicto NO, o cualquier afirmacion sobre una
    subconsulta que el propio modelo declaro SIN_RESPALDO (las demas SIN_RESPALDO ya las alinea M5)."""
    units = _units(obj.get("summary"))
    kept = []
    for u in units:
        sid = _unit_sub(u, pertinent_pids, pid_subs)
        cov = coverage.get(sid) or {}
        if cov.get("verdict") == "NO" and _ABSOLUTE_YES.search(u) and not _NEGATION.search(u):
            reason = f"contradice el veredicto NO de {sid}"
        elif cov.get("verdict") == "SIN_RESPALDO" and cov.get("reason") == "declarada_por_el_modelo":
            reason = f"afirma sobre {sid}, declarada SIN_RESPALDO"
        else:
            kept.append(u)
            continue
        removed.append({"field": "summary", "sentence": u, "reason": reason, "layer": "coherencia"})
    if len(kept) != len(units):
        obj["summary"] = " ".join(kept).strip()


def _claim_numbers(text, query):
    base = _DOC_NAME.sub(" ", D.SOR_ID.sub(" ", text or ""))
    if D.FIX_DIG06_REFS:
        base = _EXTRA_REF.sub(" ", _EDITION.sub(" ", base))
    return D.DecisionIntegrityGate.claim_numbers(base, query)


def query_word_numbers(query):
    """Cifras escritas con letra en la consulta del usuario (F4b), como cadenas de digitos."""
    return {_WORD_NUMBERS[w] for w in re.findall(r"[a-záéíóúñ]+", (query or "").lower()) if w in _WORD_NUMBERS}


def _ptext(p):
    return p.get("text_original") or p.get("text") or ""


def expand_short_quote(quote, passage, gate):
    """Cita literal corta -> su renglon completo del pasaje. Devuelve (cita, ampliada?)."""
    qn = D.norm(quote)
    if len(qn.split()) >= D.MIN_QUOTE_WORDS:
        return quote, False
    loc = gate._locate(qn, passage)
    if not loc:
        return quote, False
    text = _ptext(passage)
    a = text.rfind("\n", 0, loc["raw_start"]) + 1
    b = text.find("\n", loc["raw_end"])
    line = text[a:(len(text) if b < 0 else b)].strip()
    if len(D.norm(line).split()) < 2 or not gate._locate(D.norm(line), passage):
        return quote, False
    return line, line != quote.strip()


def _quote_valid(quote, passage, gate):
    """Literal del pasaje entregado y con extension suficiente (>= MIN_QUOTE_WORDS palabras o un renglon completo
    de al menos 2 palabras)."""
    qn = D.norm(quote)
    if not qn or not gate._locate(qn, passage):
        return False
    if len(qn.split()) >= D.MIN_QUOTE_WORDS:
        return True
    lines = {D.norm(x).strip(" .:;") for x in _ptext(passage).split("\n")}
    return len(qn.split()) >= 2 and qn.strip(" .:;") in lines


def _strip_ids(text, pids):
    """Quita de 'text' los identificadores 'pids' y limpia los corchetes o separadores que quedan vacios."""
    for pid in pids:
        text = text.replace(pid, "")
    # Separadores repetidos que deja un identificador intermedio ("[A, , C]" -> "[A, C]"), solo dentro de [] o ().
    text = re.sub(r"[\[(][^\[\]()]*[\])]",
                  lambda m: re.sub(r"([,;/|])(?:\s*[,;/|])+", r"\1", m.group(0)), text)
    text = re.sub(r"([\[(])\s*(?:[,;/|]\s*)+", r"\1", text)
    text = re.sub(r"(?:\s*[,;/|])+\s*([\])])", r"\1", text)
    text = re.sub(r"\s*(?:\[\s*\]|\(\s*\))", "", text)
    return re.sub(r"\s{2,}", " ", text).strip()


def _remove_citations(obj, pids, removed, reason, layer="1b", fields=FIELDS):
    """Retira las frases cuyas UNICAS citas son 'pids'; en las demas solo quita esos identificadores."""
    if not pids:
        return
    for field in fields:
        units = _units(obj.get(field))
        if not units:
            continue
        kept = []
        for u in units:
            ids = set(D.SOR_ID.findall(u))
            if ids and ids <= pids:
                removed.append({"field": field, "sentence": u, "reason": reason, "layer": layer})
                continue
            kept.append(_strip_ids(u, ids & pids) if ids & pids else u)
        obj[field] = " ".join(kept).strip()
    obj["citations"] = [c for c in (obj.get("citations") or [])
                        if not (set(D.SOR_ID.findall(json.dumps(c, ensure_ascii=False))) & pids)]


def _exception_candidates(quotes, delivered, gate):
    """Oraciones con marcador de excepcion de la unidad derivada de cada cita (ventana de DIG-09), literales en el
    MISMO pasaje entregado y aun no citadas."""
    out, seen = [], set()
    quoted = [D.norm(q["quote"]) for q in quotes]
    for q in quotes:
        passage = delivered[q["passage_id"]]
        canon = gate._canonical(D.norm(q["quote"]), passage)
        if canon is None:
            continue
        page, text, a, b = canon
        _unit, window = gate._window(page, text, a, b)
        for _s, _e, sent in window:
            s = " ".join(sent.split())
            sn = D.norm(s)
            if (not D.EXCEPTION_MARKER.search(s) or len(sn.split()) < 4 or sn in seen
                    or any(sn[:60] in x or x in sn for x in quoted) or not gate._locate(sn, passage)):
                continue
            seen.add(sn)
            out.append({"passage_id": q["passage_id"], "sentence": s})
            if len(out) >= MAX_EXCEPTIONS:
                return out
    return out


def _parse_json(text):
    m = re.search(r"\{.*\}", text or "", re.S)
    if not m:
        return None
    try:
        obj = json.loads(m.group(0))
    except ValueError:
        return None
    return obj if isinstance(obj, dict) else None


def _verdict_complete(verdict, n_sentences):
    """El veredicto juzga CADA frase de la respuesta (n = 1..N). Un JSON vacio, de error o parcial no cuenta como
    verificacion: sin este control, una frase sin juicio se conservaria y se emitiria como verificada."""
    items = verdict.get("sentences")
    if not isinstance(items, list):
        return False
    seen = set()
    for x in items:
        try:
            seen.add(int(x.get("n", 0)))
        except (AttributeError, TypeError, ValueError):
            continue
    return set(range(1, n_sentences + 1)) <= seen


def _lang(query):
    try:
        return "en" if D.query_language(query) == "en" else "es"
    except Exception:  # noqa: BLE001
        return "es"


def _sub_answers_in(obj, sub_ids):
    """Respuesta por subconsulta normalizada: una por id esperado, en orden. Una omitida o mal formada queda
    SIN_RESPALDO (motivo 'omitida'); las que no se pidieron se descartan."""
    given = {}
    for it in obj.get("sub_answers") or []:
        if not isinstance(it, dict):
            continue
        sid = str(it.get("id") or "").strip()
        if sid in sub_ids and sid not in given:
            verdict = str(it.get("verdict") or "").strip().upper()
            given[sid] = {"id": sid, "verdict": verdict if verdict in SUB_VERDICTS else "SIN_RESPALDO",
                          "answer": str(it.get("answer") or "").strip()}
    return {sid: given.get(sid) or {"id": sid, "verdict": "SIN_RESPALDO", "answer": "", "omitted": True}
            for sid in sub_ids}


def _summary_support(summary_units, sid, pertinent_pids, pid_subs):
    """M5: frases del resumen YA verificado que respaldan la subconsulta 'sid': citan un pasaje con cita pertinente
    que la recuperacion asigno a esa subconsulta (matched_sub_ids). Devuelve (frases, pasajes)."""
    units, pids = [], set()
    for u in summary_units:
        hit = {p for p in D.SOR_ID.findall(u) if p in pertinent_pids and sid in pid_subs.get(p, ())}
        if hit:
            units.append(u)
            pids |= hit
    return units, sorted(pids)


def _finalize_sub_answers(obj, subs, sub_ids, pertinent_pids, removed, lang, summary_units=(), pid_subs=None):
    """Vuelca los campos virtuales verificados a 'sub_answers' y devuelve la cobertura por subconsulta.
    M5: una subconsulta que se queda sin frases (o sin cita pertinente) por la verificacion, pero cuyo contenido el
    resumen verificado SI respalda con un pasaje de esa subconsulta, toma esas frases del resumen y conserva el
    veredicto del modelo: el desglose no puede ser mas estricto que el resumen que se muestra a la vez."""
    pid_subs = pid_subs or {}
    coverage, out = {}, []
    for sid in sub_ids:
        key = SUB_PREFIX + sid
        entry = dict(subs[sid])
        text = str(obj.pop(key, "") or "").strip()
        if _placeholder(text):
            text = ""
        cited = sorted(set(D.SOR_ID.findall(text)) & pertinent_pids)
        n_removed = sum(1 for r in removed if r.get("field") == key)
        reason = None
        if entry.pop("omitted", False):
            reason = "omitida"
        elif entry["verdict"] != "SIN_RESPALDO" and not text:
            reason = "sin_frases_respaldadas"
        elif entry["verdict"] != "SIN_RESPALDO" and not cited:
            reason = "sin_cita_pertinente"
        elif entry["verdict"] == "SIN_RESPALDO":
            reason = "declarada_por_el_modelo"
        if reason in ("sin_frases_respaldadas", "sin_cita_pertinente"):
            units, pids = _summary_support(summary_units, sid, pertinent_pids, pid_subs)
            if units:
                text, cited, reason = " ".join(units), pids, None
                entry["aligned_with_summary"] = True
        if reason and reason != "declarada_por_el_modelo":
            entry.update(verdict="SIN_RESPALDO", answer=NO_SUPPORT_TEXT[lang])
        elif entry["verdict"] == "SIN_RESPALDO":
            entry["answer"] = text or NO_SUPPORT_TEXT[lang]
        else:
            entry["answer"] = text
        aligned = entry.pop("aligned_with_summary", False)
        out.append(entry)
        coverage[sid] = {"verdict": entry["verdict"],
                         "status": "SIN_RESPALDO" if entry["verdict"] == "SIN_RESPALDO" else "RESPALDADA",
                         "reason": reason, "cited_passages": cited, "removed_sentences": n_removed}
        if aligned:
            coverage[sid]["source"] = "resumen_verificado"
    obj["sub_answers"] = out
    return coverage


SUPPORT_NOTE = (" Passages whose header says OFFICIAL IJF GUIDE (authority level 2) or COMPLEMENTARY IJF REGULATION"
                " (authority level 3) are official IJF documents: they also count as support for a sentence, but they"
                " never override an SOR passage.")


def _passage_header(pid, p):
    level = p.get("authority_level")
    if level == 2:
        return f"<<{pid}>> OFFICIAL IJF GUIDE (authority level 2)"
    if level == 3:
        return f"<<{pid}>> COMPLEMENTARY IJF REGULATION (authority level 3)"
    return f"<<{pid}>>"


def build_prompt(question, passages, quotes, exceptions, sentences):
    support = any(p.get("authority_level") in SUPPORT_AUTHORITY_LEVELS for p in passages.values())
    return PROMPT.format(
        question=question,
        support_note=SUPPORT_NOTE if support else "",
        passages="\n\n".join(f"{_passage_header(pid, p)}\n{_ptext(p)}" for pid, p in passages.items()),
        quotes="\n".join(f"[{i + 1}] {q['quote']}" for i, q in enumerate(quotes)) or "(none)",
        exceptions="\n".join(f"[{i + 1}] {e['sentence']}" for i, e in enumerate(exceptions)) or "(none)",
        sentences="\n".join(f"[{i + 1}] {s['text']}" for i, s in enumerate(sentences)) or "(none)")


def verify(answer, query, search_query_en, evidence, related, gate, llm_call=None,
           supplementary_texts=(), instruction_text="", sub_queries=None, support_passages=()):
    """Verifica y corrige 'answer' (JSON del contrato). Devuelve (respuesta_json, registro).

    support_passages (M9c): pasajes de nivel 2-3 entregados al modelo ({passage_id|chunk_id, authority_level,
    text_original}); respaldo literal no decisorio (ver el docstring del modulo).

    sub_queries (M3): subconsultas de la descomposicion ([{'id', 'question_es', ...}]); con 2 o mas, cada
    'sub_answers' se verifica por separado (ver el docstring del modulo).

    llm_call(prompt) -> (texto, usage_dict, modelo) o lanza excepcion.
    registro['decision'] es 'PERMITIR' o 'ABSTENER' (compatible con el flujo de ADA); el detalle va en
    registro['verification']."""
    rec = {"version": "V4", "mode": "LLM", "removed": [], "expanded_quotes": [], "added_exceptions": [],
           "negative": False, "verifier": None, "reasons": []}

    def result(decision, ans):
        failed = [] if decision == "PERMITIR" else (rec["reasons"] or ["verificacion_v4"])
        return ans, {"decision": decision, "failed_checks": failed, "verification": rec, "version": "V4"}

    obj = D.parse_answer(answer)
    if obj is None:
        rec["reasons"].append("DIG-00_JSON")
        return result("ABSTENER", answer)
    obj = dict(obj)
    sub_ids = [str(s.get("id")) for s in (sub_queries or []) if isinstance(s, dict) and s.get("id")]
    sub_mode = len(sub_ids) >= 2
    subs = {}
    fields = FIELDS
    if sub_mode:
        # Cada respuesta por subconsulta es un campo virtual: pasa por las mismas capas que el resto del texto.
        subs = _sub_answers_in(obj, sub_ids)
        for sid in sub_ids:
            obj[SUB_PREFIX + sid] = subs[sid]["answer"]
        fields = FIELDS + tuple(SUB_PREFIX + sid for sid in sub_ids)
    delivered = {p.get("passage_id"): p for p in [*evidence, *related] if p.get("passage_id")}
    support = support_map(support_passages)
    support_quotes = _support_quotes(obj, support, gate, rec) if support or obj.get("doctrine_quotes") else []
    gate_related = [*related, *support.values()]   # DIG-08: el texto oficial de nivel 2-3 no es huella SHADOW
    negative = str(obj.get("answerability", "")).strip().upper() == "EVIDENCIA_INSUFICIENTE"
    rec["negative"] = negative

    # ---- Capa 1a: citas literales (ampliacion de citas cortas) -------------------------------------------------
    quotes = []
    for q in obj.get("evidence_quotes") or []:
        if not isinstance(q, dict) or q.get("passage_id") not in delivered:
            continue
        text, expanded = expand_short_quote(str(q.get("quote") or ""), delivered[q["passage_id"]], gate)
        if _quote_valid(text, delivered[q["passage_id"]], gate):
            if expanded:
                rec["expanded_quotes"].append({"passage_id": q["passage_id"], "from": q.get("quote"), "to": text})
            quotes.append(dict(q, quote=text))
    # ---- Capa 1b: pasajes citados sin cita valida ---------------------------------------------------------------
    visible = json.dumps({k: obj.get(k) for k in (*fields, "citations")}, ensure_ascii=False)
    cited = set(D.SOR_ID.findall(visible))
    with_quote = {q["passage_id"] for q in quotes}
    _remove_citations(obj, cited - with_quote, rec["removed"], "pasaje citado sin cita literal valida", fields=fields)
    # ---- Capa 1c: cifras afirmadas sin respaldo en los pasajes citados ------------------------------------------
    support_text = " ".join([_ptext(delivered[pid]) for pid in with_quote]
                            + [_ptext(support[pid]) for pid in dict.fromkeys(q["passage_id"] for q in support_quotes)])
    ok_nums = D.numbers_in(support_text) | D.numbers_in(f"{query} {search_query_en or ''}") | query_word_numbers(query)
    summary_units_before = len(_units(obj.get("summary")))
    for field in fields:
        units = _units(obj.get(field))
        if not units:
            continue
        kept = []
        for u in units:
            nums = _claim_numbers(u, query) - ok_nums
            if nums:
                rec["removed"].append({"field": field, "sentence": u, "reason": f"cifras sin respaldo {sorted(nums)}",
                                       "layer": "1c"})
            else:
                kept.append(u)
        obj[field] = " ".join(kept).strip()
    # ---- Capa 1d: referencias normativas (solo registro, ADA_REFERENCE_CHECK=shadow) ----------------------------
    if reference_check_mode() == "shadow":
        rec["references"] = reference_shadow(obj)

    # ---- Capa 2: verificador LLM --------------------------------------------------------------------------------
    sentences = [{"field": f, "text": u} for f in fields for u in _units(obj.get(f))]
    exceptions = _exception_candidates(quotes, delivered, gate) if quotes else []
    passages = {pid: delivered[pid] for pid in dict.fromkeys(q["passage_id"] for q in quotes)}
    passages.update({pid: support[pid] for pid in dict.fromkeys(q["passage_id"] for q in support_quotes)})
    verdict = None
    if llm_call is not None and sentences:
        prompt = build_prompt(query, passages, quotes, exceptions, sentences)
        t0 = time.time()
        try:
            text, usage, model = llm_call(prompt)
            verdict = _parse_json(text)
            parsed = verdict is not None
            if parsed and not _verdict_complete(verdict, len(sentences)):
                verdict = None   # veredicto vacio o parcial: modo reducido (decide el DIG completo)
            rec["verifier"] = {"model": model, "usage": usage or {}, "secs": round(time.time() - t0, 2),
                               "parsed": parsed, "complete": verdict is not None}
        except Exception as e:  # noqa: BLE001 - cualquier fallo del proveedor activa el modo degradado
            rec["verifier"] = {"model": None, "usage": {}, "secs": round(time.time() - t0, 2),
                               "error": re.sub(r"key=[^&\s'\"]+", "key=REDACTED", f"{type(e).__name__}: {e}")[:200]}
    answers_question = True
    if verdict is not None:
        qv = {int(x.get("n", 0)): bool(x.get("pertinent")) for x in verdict.get("quotes") or [] if isinstance(x, dict)}
        sv = {int(x.get("n", 0)): x for x in verdict.get("sentences") or [] if isinstance(x, dict)}
        ev = {int(x.get("n", 0)): bool(x.get("relevant")) for x in verdict.get("exceptions") or [] if isinstance(x, dict)}
        answers_question = bool(verdict.get("answers_question", True))
        # Frases sin respaldo (una frase sin veredicto se conserva: solo se retira lo que el verificador rechaza).
        drop = {i for i, s in enumerate(sentences, 1) if i in sv and not sv[i].get("supported", True)}
        for i in sorted(drop):
            rec["removed"].append({"field": sentences[i - 1]["field"], "sentence": sentences[i - 1]["text"],
                                   "reason": "sin respaldo en los pasajes: " + str(sv[i].get("unsupported") or "")[:200],
                                   "layer": "2"})
        for field in fields:
            kept = [s["text"] for i, s in enumerate(sentences, 1) if s["field"] == field and i not in drop]
            if _units(obj.get(field)):
                obj[field] = " ".join(kept).strip()
        # Citas no pertinentes; los pasajes que se quedan sin cita pertinente dejan de citarse.
        quotes = [q for i, q in enumerate(quotes, 1) if qv.get(i, True)]
        pertinent_pids = {q["passage_id"] for q in quotes}
        _remove_citations(obj, with_quote - pertinent_pids, rec["removed"], "pasaje citado sin cita pertinente", layer="2",
                          fields=fields)
        # Capa 3: excepciones pertinentes -> se anaden con su cita literal.
        added = [e for i, e in enumerate(exceptions, 1) if ev.get(i)]
        if added:
            extra = " ".join(f"Excepción: «{e['sentence']}» [{e['passage_id']}]." for e in added)
            base = "" if _placeholder(obj.get("conditions_and_exceptions")) else str(obj.get("conditions_and_exceptions"))
            obj["conditions_and_exceptions"] = f"{base} {extra}".strip()
            quotes += [{"passage_id": e["passage_id"], "quote": e["sentence"], "supports": "excepción"} for e in added]
            rec["added_exceptions"] = added
    else:
        # Sin verificador: la pertinencia y el resto de controles los decide el DIG completo (mas abajo).
        rec["mode"] = "REDUCIDA" if (llm_call is None or sentences) else "SIN_CONTENIDO"
        answers_question = bool(quotes) or negative

    _strip_pruned_fields(obj, fields, rec)
    _tidy_fields(obj, fields, rec)
    remaining_ids = set(D.SOR_ID.findall(json.dumps({k: obj.get(k) for k in fields}, ensure_ascii=False)))
    supported_subs = []
    if sub_mode:
        lang = _lang(query)
        pid_subs = {p.get("passage_id"): set(p.get("matched_sub_ids") or ())
                    for p in [*evidence, *related] if p.get("passage_id")}
        rec["subquery_coverage"] = _finalize_sub_answers(obj, subs, sub_ids, {q["passage_id"] for q in quotes},
                                                         rec["removed"], lang, summary_units=_units(obj.get("summary")),
                                                         pid_subs=pid_subs)
        _summary_coherence(obj, rec["subquery_coverage"], {q["passage_id"] for q in quotes}, pid_subs, rec["removed"])
        _strip_pruned_fields(obj, ("summary",), rec)
        supported_subs = [s for s in obj["sub_answers"] if s["verdict"] != "SIN_RESPALDO"]
        if _placeholder(obj.get("summary")):
            # El veredicto unificado se quedo sin frases respaldadas: se compone con las respuestas verificadas.
            obj["summary"] = (" ".join(f"({s['id']}) {s['answer']}" for s in supported_subs)
                              if supported_subs else ALL_UNSUPPORTED_TEXT[lang])
            rec["summary_rebuilt"] = True
        if supported_subs and len(supported_subs) < len(obj["sub_answers"]):
            # H5: respuesta parcial. El resumen declara su alcance verificado, sin afirmar lo que no tiene respaldo.
            obj["summary"] = f"{obj['summary']} {PARTIAL_SCOPE_TEXT[lang]}".strip()
            rec["summary_scope_note"] = [s["id"] for s in obj["sub_answers"] if s["verdict"] == "SIN_RESPALDO"]
        n_sub = len(obj["sub_answers"])
        obj["response_kind"] = ("COMPLETA" if len(supported_subs) == n_sub
                                else "NO_CUBIERTA" if not supported_subs else "PARCIAL")
        # Toda subconsulta queda contestada (respaldada o SIN_RESPALDO): la respuesta se presenta como respuesta, igual
        # que una respuesta negativa verificada.
        obj["answerability"] = "RESPALDADA"
    for field in FIELDS:
        if not str(obj.get(field) or "").strip():
            obj[field] = "No aplica" if field != "limitations" else "Ninguna"
    obj["evidence_quotes"] = quotes
    fixed = json.dumps(obj, ensure_ascii=False)

    # ---- Decision ---------------------------------------------------------------------------------------------
    if sub_mode and verdict is not None:
        # Respaldo por subconsulta: lo no respaldado ya es SIN_RESPALDO dentro de la respuesta. Solo abstienen toda
        # la consulta los controles duros (DIG-04/DIG-08), igual que en el resto de modos.
        if not answers_question:
            rec["answers_question"] = False
        hard = gate.evaluate(fixed, query, search_query_en, evidence, gate_related,
                             supplementary_texts=supplementary_texts, instruction_text=instruction_text)
        rec["hard_checks"] = {c["code"]: c["passed"] for c in hard["checks"] if c["code"] in HARD_CHECKS}
        rec["reasons"] += [c for c, ok in rec["hard_checks"].items() if not ok]
        return result("ABSTENER" if rec["reasons"] else "PERMITIR", fixed)
    if _placeholder(obj.get("summary")):
        rec["reasons"].append("sin_respuesta_respaldada")
        if summary_units_before:
            # F4b: trazabilidad de por que se vacio un resumen que SI tenia contenido (capa y motivo de cada frase).
            cut = [r for r in rec["removed"] if r.get("field") == "summary"]
            rec["summary_trace"] = {"units_before": summary_units_before,
                                    "emptied_by_layers": sorted({r.get("layer") or "?" for r in cut}),
                                    "removed": [{"layer": r.get("layer"), "reason": r.get("reason")} for r in cut]}
    if not answers_question:
        rec["reasons"].append("no_responde_la_pregunta")
    if not negative and not (remaining_ids & {q["passage_id"] for q in quotes}):
        rec["reasons"].append("sin_cita_pertinente")
    if negative:
        if _claim_numbers(obj.get("summary") or "", query):
            rec["reasons"].append("respuesta_negativa_con_cifras")
        if verdict is None:
            rec["reasons"].append("respuesta_negativa_sin_verificador")
    hard = gate.evaluate(fixed, query, search_query_en, evidence, gate_related,
                         supplementary_texts=supplementary_texts, instruction_text=instruction_text)
    rec["hard_checks"] = {c["code"]: c["passed"] for c in hard["checks"] if c["code"] in HARD_CHECKS}
    rec["reasons"] += [c for c, ok in rec["hard_checks"].items() if not ok]
    if verdict is None and hard.get("decision") != "PERMITIR":
        # Modo reducido: sin verificacion semantica decide el DIG (sobre la respuesta ya corregida por la capa 1).
        rec["dig_fallback"] = list(hard.get("failed_checks") or [])
        rec["reasons"] += [c for c in rec["dig_fallback"] if c not in rec["reasons"]] or ["DIG"]
    if rec["reasons"]:
        return result("ABSTENER", fixed)
    if negative:
        obj["answerability"] = "RESPALDADA"   # respuesta negativa verificada: se presenta como respuesta
        obj["response_kind"] = "NO_CUBIERTA"
        fixed = json.dumps(obj, ensure_ascii=False)
    return result("PERMITIR", fixed)
