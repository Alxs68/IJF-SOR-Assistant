"""Presentacion de la respuesta unica (ADA_UNIFIED_ANSWER=1).

Compone en UN solo bloque todo el contenido generado y verificado por el DIG (summary, normative_basis,
conditions_and_exceptions, extended_analysis, limitations). No genera contenido: solo ordena y omite los
marcadores vacios ("No aplica", "Ninguna"). Sin dependencias de Streamlit para poder probarse.
"""
import os
import re
import unicodedata

UNIFIED_FIELDS = ("summary", "normative_basis", "conditions_and_exceptions", "extended_analysis", "limitations")
PLACEHOLDERS = {"", "no aplica", "not applicable", "n/a", "ninguna", "none", "non applicable", "aucune", "nenhuma",
                "não se aplica", "nao se aplica"}
TITLES = {
    "es": {"summary": "Respuesta", "normative_basis": "Regla normativa aplicable",
           "conditions_and_exceptions": "Condiciones, excepciones y diferencias por categoría",
           "extended_analysis": "Aplicación al caso", "limitations": "Límites de la evidencia documental",
           "header": "Respuesta oficial (verificada con el SOR 2026)",
           "header_clarify": "Solicitud de aclaración", "header_abstain": "Abstención normativa"},
    "en": {"summary": "Answer", "normative_basis": "Applicable rule",
           "conditions_and_exceptions": "Conditions, exceptions and category differences",
           "extended_analysis": "Application to the case", "limitations": "Limits of the documentary evidence",
           "header": "Official answer (verified against SOR 2026)",
           "header_clarify": "Clarification needed", "header_abstain": "Normative abstention"},
}


# ---------------------------------------------------------------------------------------------------------------
# Consultas compuestas (M4): veredicto unificado y desglose por subconsulta a la vista; la fundamentacion
# (regla aplicable y aplicacion al caso) y las pildoras del visor van en un desplegable cerrado. Solo cuando la
# respuesta trae 'sub_answers' verificados por V4; una consulta simple se presenta exactamente como antes.
# ---------------------------------------------------------------------------------------------------------------
TRACE_FIELDS = ("normative_basis", "extended_analysis")
VERDICT_STYLES = {
    "SI": ("✅", "verdict-si"), "NO": ("⛔", "verdict-no"),
    "CONDICIONAL": ("⚠️", "verdict-condicional"), "SIN_RESPALDO": ("❔", "verdict-sin-respaldo"),
}
COMPOUND_LABELS = {
    "es": {"SI": "Sí", "NO": "No", "CONDICIONAL": "Condicional", "SIN_RESPALDO": "Sin respaldo documental",
           "breakdown": "Desglose por subconsulta",
           "trace": "⚖️ Ver trazabilidad normativa y artículos aplicados (SOR)"},
    "en": {"SI": "Yes", "NO": "No", "CONDICIONAL": "Conditional", "SIN_RESPALDO": "No documentary support",
           "breakdown": "Breakdown by sub-question",
           "trace": "⚖️ View normative traceability and applied articles (SOR)"},
}


def compound_label(key, lang="es"):
    return COMPOUND_LABELS["en" if lang == "en" else "es"][key]


def sub_answers_view(struct, lang="es"):
    """[{id, verdict, icon, label, css, answer}] de las subrespuestas verificadas, en su orden. Una entrada sin id o
    con veredicto desconocido se omite; sin texto, se muestra como sin respaldo. [] si no hay desglose."""
    items = (struct or {}).get("sub_answers") if isinstance(struct, dict) else None
    if not isinstance(items, list):
        return []
    labels = COMPOUND_LABELS["en" if lang == "en" else "es"]
    out = []
    for it in items:
        if not isinstance(it, dict):
            continue
        sid = str(it.get("id") or "").strip()
        verdict = str(it.get("verdict") or "").strip().upper()
        answer = str(it.get("answer") or "").strip()
        if not sid or verdict not in VERDICT_STYLES:
            continue
        if is_placeholder(answer):
            verdict, answer = "SIN_RESPALDO", ""
        icon, css = VERDICT_STYLES[verdict]
        out.append({"id": sid, "verdict": verdict, "icon": icon, "label": labels[verdict], "css": css,
                    "answer": answer})
    return out


def has_sub_answers(struct):
    return bool(sub_answers_view(struct))


SCENARIO_LABELS = {
    "es": {
        "title": "Análisis por escenarios",
        "condition": "Supuesto",
        "cites": "Respaldo",
        "unsupported": "Sin regulación expresa",
    },
    "en": {
        "title": "Analysis by scenario",
        "condition": "Condition",
        "cites": "Support",
        "unsupported": "No express regulation",
    },
}


def scenario_label(key, lang="es"):
    return SCENARIO_LABELS["en" if lang == "en" else "es"][key]


def _is_unsupported_scenario(scenario, verdict, citations):
    """V4 (M10c) marca cada escenario con 'status' (RESPALDADO / SIN_REGULACION_EXPRESA): manda ese estado. Sin el
    (respuesta no verificada), una rama sin veredicto o sin citas cuenta como sin respaldo."""
    status = str(scenario.get("status") or "").strip().upper()
    if status:
        return status != "RESPALDADO"
    return not str(verdict or "").strip() or is_placeholder(verdict) or not citations


def scenarios_view(struct, lang="es"):
    """[{label, condition, verdict, citations, supported, icon, css}] para consultas CONTRAST/CONDITIONAL (M10c/M10d).
    Ordena las ramas sin duplicar contenido ni inventar citas."""
    items = (struct or {}).get("scenarios") if isinstance(struct, dict) else None
    if not isinstance(items, list):
        return []
    out = []
    for sc in items:
        if not isinstance(sc, dict):
            continue
        label = str(sc.get("label") or "").strip()
        condition = str(sc.get("condition") or "").strip()
        verdict = str(sc.get("verdict") or "").strip()
        cits = [str(c).strip() for c in (sc.get("citations") or []) if str(c or "").strip()]
        if not label and not condition and not verdict:
            continue
        title = label or condition
        show_condition = condition if (condition and condition.casefold() != title.casefold()) else ""
        unsupported = _is_unsupported_scenario(sc, verdict, cits)
        out.append({
            "label": title,
            "condition": show_condition,
            "verdict": verdict or SCENARIO_LABELS["en" if lang == "en" else "es"]["unsupported"],
            "citations": [] if unsupported else cits,
            "supported": not unsupported,
            "icon": "❔" if unsupported else "🔀",
            "css": "scenario-unsupported" if unsupported else "scenario-supported",
        })
    return out


def compound_sections(struct, lang="es"):
    """(visibles, trazabilidad): reparte unified_sections entre la vista principal (veredicto, condiciones,
    limites) y el desplegable de trazabilidad (regla aplicable y aplicacion al caso). No genera contenido.
    M11c: el bloque de condiciones omite las frases que el desglose por subconsulta ya dice."""
    sections = unified_sections(struct, lang)
    answers = [sa["answer"] for sa in sub_answers_view(struct, lang) if sa.get("answer")]
    if answers:
        sections = [(f, title, drop_repeated_sentences(text, answers) if f == "conditions_and_exceptions" else text)
                    for f, title, text in sections]
        sections = [s for s in sections if s[2]]
    return ([s for s in sections if s[0] not in TRACE_FIELDS], [s for s in sections if s[0] in TRACE_FIELDS])


# M11c: una frase se considera repetida si al menos REPEAT_COVERAGE de sus palabras de contenido (4+ letras, sin
# acentos ni identificadores SOR) figuran en una misma frase de otro bloque y no cita un pasaje que esa frase no cite.
REPEAT_COVERAGE = 0.8
_CONTENT_WORD = re.compile(r"[a-z0-9][a-z0-9\-]{3,}")
_SENTENCE_SPLIT = re.compile(r"(?<=[.!?;])\s+(?=[A-ZÁÉÍÓÚÑ¿¡(\[])")


def _content_tokens(text):
    folded = "".join(c for c in unicodedata.normalize("NFD", _SOR_ID.sub(" ", text or "").lower())
                     if unicodedata.category(c) != "Mn")
    return set(_CONTENT_WORD.findall(folded))


def _sentences(text):
    return [s.strip() for s in _SENTENCE_SPLIT.split(str(text or "")) if s.strip()]


def drop_repeated_sentences(text, others):
    """Texto sin las frases que ya dicen los textos de 'others' (M11c). No reescribe ni genera contenido."""
    ref = [(_content_tokens(s), set(_SOR_ID.findall(s))) for o in others for s in _sentences(o)]
    kept = []
    for s in _sentences(text):
        toks, ids = _content_tokens(s), set(_SOR_ID.findall(s))
        repeated = bool(toks) and any(len(toks & rt) >= REPEAT_COVERAGE * len(toks) and ids <= rids
                                      for rt, rids in ref)
        if not repeated:
            kept.append(s)
    return " ".join(kept)


ORIGIN_LABELS = {
    "es": {"LLM": "Respuesta LLM", "LOCAL": "Respuesta local", "MIXTA": "Respuesta mixta",
           "SIN_RESPUESTA": "Sin respuesta", "ACLARACION": "Solicitud de aclaración",
           "llm_desc": "generada por {prov} ({model}) a partir de la evidencia SOR recuperada y verificada por el control de integridad",
           "local_desc": "presentada directamente desde la recuperación local, sin modelo generativo",
           "none_desc": "no se emite dictamen", "clar_desc": "la consulta admite respuestas normativas distintas",
           "fallback": "respaldo automático: {primary} no disponible", "consulted": "modelo consultado: {prov}",
           "v4_llm": "respaldo verificado frase a frase por {model}", "v4_reduced": "verificación reducida (sin verificador LLM)",
           "v4_removed": "se retiró contenido sin respaldo", "v4_negative": "los pasajes del SOR no contienen lo consultado"},
    "en": {"LLM": "LLM answer", "LOCAL": "Local answer", "MIXTA": "Mixed answer",
           "SIN_RESPUESTA": "No answer", "ACLARACION": "Clarification request",
           "llm_desc": "generated by {prov} ({model}) from the retrieved SOR evidence and checked by the integrity control",
           "local_desc": "presented directly from local retrieval, without a generative model",
           "none_desc": "no ruling is issued", "clar_desc": "the query admits different normative answers",
           "fallback": "automatic fallback: {primary} unavailable", "consulted": "model consulted: {prov}",
           "v4_llm": "support verified sentence by sentence by {model}", "v4_reduced": "reduced verification (no LLM verifier)",
           "v4_removed": "unsupported content was removed", "v4_negative": "the SOR passages do not contain what was asked"},
}


def response_origin(res):
    """Origen REAL de la respuesta, derivado del flujo ejecutado (no del contenido):
    LLM = el texto mostrado procede de la llamada de analisis del modelo; LOCAL = exito sin modelo generativo;
    ACLARACION = solicitud de aclaracion verificada; SIN_RESPUESTA = abstencion o error. MIXTA no se emite: el flujo
    actual no combina texto local con texto generado. 'modelo_consultado' indica si el modelo llego a ejecutarse
    aunque su respuesta se descartara."""
    res = res or {}
    meta = res.get("llm_meta") or {}
    prov, model = meta.get("successful_provider"), meta.get("successful_model")
    status = res.get("status")
    if status == "SUCCESS":
        tipo = "LLM" if prov else "LOCAL"
    elif status == "CLARIFICATION_REQUIRED":
        tipo = "ACLARACION"
    else:
        tipo = "SIN_RESPUESTA"
    out = {"tipo": tipo, "estado": status, "proveedor": prov, "modelo": model,
           "fallback": bool(meta.get("fallback_triggered")), "proveedor_primario": meta.get("primary_provider"),
           "modelo_consultado": bool(prov), "motivo": res.get("mode") if tipo == "SIN_RESPUESTA" else None}
    ver = (res.get("decision_integrity") or {}).get("verification")
    if isinstance(ver, dict):   # verificacion V4 (ADA_VERIFICATION_V4=1)
        out["verificacion"] = {"modo": ver.get("mode"), "modelo": (ver.get("verifier") or {}).get("model"),
                               "retirado": len(ver.get("removed") or []),
                               "excepciones_anadidas": len(ver.get("added_exceptions") or []),
                               "negativa": bool(ver.get("negative"))}
    return out


def origin_badge(origin, lang="es"):
    """(tipo, titulo, descripcion) para la interfaz."""
    t = ORIGIN_LABELS["en" if lang == "en" else "es"]
    o = origin or {}
    tipo = o.get("tipo") or "SIN_RESPUESTA"
    if tipo == "LLM":
        desc = t["llm_desc"].format(prov=o.get("proveedor") or "LLM", model=o.get("modelo") or "?")
        if o.get("fallback"):
            desc += "; " + t["fallback"].format(primary=o.get("proveedor_primario") or "?")
        v = o.get("verificacion")
        if v:
            desc += "; " + (t["v4_llm"].format(model=v.get("modelo") or "?") if v.get("modo") == "LLM" else t["v4_reduced"])
            if v.get("retirado"):
                desc += "; " + t["v4_removed"]
            if v.get("negativa"):
                desc += "; " + t["v4_negative"]
    elif tipo == "LOCAL":
        desc = t["local_desc"]
    elif tipo == "ACLARACION":
        desc = t["clar_desc"]
    else:
        desc = t["none_desc"] + (("; " + t["consulted"].format(prov=o["proveedor"])) if o.get("modelo_consultado") else "")
    return tipo, t.get(tipo, tipo), desc


def is_placeholder(text):
    return str(text or "").strip().strip(".").strip().lower() in PLACEHOLDERS


def unified_enabled(struct=None):
    """La respuesta se presenta unificada si el analisis la produjo asi o si el modo esta activo."""
    if isinstance(struct, dict) and struct.get("answer_mode") == "UNIFIED":
        return True
    return os.environ.get("ADA_UNIFIED_ANSWER", "").strip() == "1"


def unified_header(struct, lang="es"):
    t = TITLES["en" if lang == "en" else "es"]
    status = (struct or {}).get("response_status")
    return t["header_clarify"] if status == "CLARIFICATION_REQUIRED" else t["header_abstain"] if status == "ABSTAIN" else t["header"]


def unified_sections(struct, lang="es"):
    """[(campo, titulo, texto)] en orden de lectura; el summary va primero y sin titulo propio.
    En abstencion y aclaracion solo se muestra el mensaje principal y, si aporta, su motivo."""
    t = TITLES["en" if lang == "en" else "es"]
    struct = struct or {}
    out = []
    for field in UNIFIED_FIELDS:
        text = str(struct.get(field) or "").strip()
        if is_placeholder(text):
            continue
        if field == "limitations" and struct.get("response_status") in ("ABSTAIN", "CLARIFICATION_REQUIRED") \
                and text in str(struct.get("summary") or ""):
            continue  # el motivo ya figura en el mensaje principal
        out.append((field, "" if field == "summary" else t[field], text))
    return out


# ---------------------------------------------------------------------------------------------------------------
# EXPERIMENTAL (ADA_EVIDENCE_USED_ONLY; "0" lo desactiva): normas de soporte = pasajes que SUSTENTAN la respuesta.
# Cada frase visible de la respuesta lleva el identificador [SOR-...] del pasaje que la respalda (contrato de
# respuesta; V4 retira las frases sin respaldo y anade las excepciones con su identificador). Las tarjetas de
# evidencia se limitan a esos pasajes, en orden de aparicion: regla, relaciones, excepciones y condiciones que la
# respuesta explica. Los pasajes recuperados o declarados por el modelo que el texto no usa no se muestran. Sin
# llamadas al modelo: solo se lee la respuesta final.
# ---------------------------------------------------------------------------------------------------------------
import re as _re

_SOR_ID = _re.compile(r"SOR-[A-Za-z0-9]+-[A-Za-z0-9]+-P\d+-S\d+")


def evidence_used_enabled():
    return os.environ.get("ADA_EVIDENCE_USED_ONLY", "1").strip() != "0"


def used_passage_ids(texts):
    """Identificadores SOR citados en los textos visibles, en orden de primera aparicion."""
    out = []
    for text in texts:
        for pid in _SOR_ID.findall(str(text or "")):
            if pid not in out:
                out.append(pid)
    return out


def select_used_evidence(rich_by_id, visible_texts):
    """Fichas de evidencia de los pasajes ENTREGADOS citados en el texto visible. Se omite una ficha identica a otra
    ya incluida (misma pagina y mismo fragmento). None si el texto no cita ningun pasaje entregado: entonces se
    conserva el comportamiento anterior (citas declaradas por el modelo)."""
    ids = [pid for pid in used_passage_ids(visible_texts) if pid in rich_by_id]
    if not ids:
        return None
    out, seen = [], set()
    for pid in ids:
        card = rich_by_id[pid]
        fragment = str(card.get("text_snippet") or card.get("exact_quote") or "").strip()
        key = (card.get("page_number"), fragment)
        if fragment and key in seen:
            continue
        seen.add(key)
        out.append(card)
    return out
