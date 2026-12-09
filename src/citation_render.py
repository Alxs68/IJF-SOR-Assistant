"""Renderizado seguro de las referencias normativas en la interfaz (solo presentacion).

Restaura, sin tocar el texto verificado ni el flujo de generacion/verificacion:
  - enlaces clicables al PDF oficial del SOR en la pagina citada (distintivo "📄 Pág. N" donde el modelo puso el
    identificador tecnico, que nunca se muestra);
  - resaltado de las menciones normativas ("Artículo 6.4.2"), enlazadas a la pagina solo si el Nivel 1 de
    reference_integrity confirma que la etiqueta esta en el pasaje citado;
  - pildoras "📍 Art. X · Pág. N" construidas con las citas certificadas de la respuesta;
  - enlaces a normas complementarias solo si la URL resuelta es un documento concreto de un dominio permitido.

Reglas de seguridad:
  - el texto del modelo se escapa siempre (sanitize_presentation_html); el unico HTML que se anade lo construye este
    modulo con valores escapados;
  - ningun destino procede del texto: las URL se construyen con la base oficial y la pagina de las citas
    certificadas, o con la URL resuelta por el RRM para normas complementarias, y pasan una lista blanca;
  - un identificador que no esta entre las citas certificadas, o sin pagina conocida, no genera enlace ni pagina;
  - los enlaces Markdown y las URL sueltas que escriba el modelo se neutralizan (no se vuelven clicables).
Sin dependencias de Streamlit para poder probarse.
"""
import html
import os
import re
import urllib.parse

from response_structurer import clean_presentation_text, sanitize_presentation_html

PRIMARY_DOC_ID = "SOR_2026_08_14"
ROLE_LABELS = {
    "es": {
        "DOCTRINA_INTERPRETATIVA": "Doctrina Interpretativa",
        "REGLAMENTO_COMPLEMENTARIO": "Reglamento Complementario",
        "NORMA_PRIMARIA": "Norma Primaria",
    },
    "en": {
        "DOCTRINA_INTERPRETATIVA": "Interpretive Doctrine",
        "REGLAMENTO_COMPLEMENTARIO": "Complementary Regulation",
        "NORMA_PRIMARIA": "Primary Rule",
    },
}
_AUX_SHORT_NAMES = {
    "EXPLANATORY_GUIDE": {"es": "Guía Arbitral IJF", "en": "IJF Referee Guide"},
    "ATHLETE_ELIGIBILITY": {"es": "Elegibilidad IJF", "en": "IJF Athlete Eligibility"},
    "CODE_OF_ETHICS_2023_02_27": {"es": "Código de Ética IJF", "en": "IJF Code of Ethics"},
    "DISCIPLINARY_CODE_2023_05_04": {"es": "Código Disciplinario IJF", "en": "IJF Disciplinary Code"},
    "GOVERNANCE_POLICIES": {"es": "Gobernanza IJF", "en": "IJF Governance Policies"},
    "LA28_QUALIFICATION_FAQ_2026_06_12": {"es": "FAQ LA28 IJF", "en": "IJF LA28 FAQ"},
    "LA28_QUALIFICATION_SYSTEM_2026_05_12": {"es": "Sistema Clasif. LA28", "en": "IJF LA28 Qualification"},
}

SOR_PDF_URL = ("https://78884ca60822a34fb0e6-082b8fd5551e97bc65e327988b444396.ssl.cf3.rackcdn.com/up/2026/08/"
               "IJF_Sport_and_Organisation_Rul-1787430903.pdf")
SOR_DOC_LABEL = "IJF SOR 2026-08"
SOR_PDF_HOSTS = frozenset({"78884ca60822a34fb0e6-082b8fd5551e97bc65e327988b444396.ssl.cf3.rackcdn.com"})
COMPLEMENTARY_HOSTS = frozenset({"www.ijf.org", "ijf.org", "rules.ijf.org", "referee.ijf.org"}) | SOR_PDF_HOSTS
SOR_ID = re.compile(r"^SOR-2026-08-P\d{3}-S\d{3}$")
COMP_ID = re.compile(r"^(?:KUN|CHK)-[A-Za-z0-9_-]+$")
AUX_ID = re.compile(r"^AUX-\d+$")
OK_VERDICTS = ("OK", "OK_REF_CRUZADA", "OK_ARTICULO_CLAUSULA")

# Marcadores internos (caracteres de uso privado: no los altera ni el limpiador ni el escapado HTML).
_C_OPEN, _C_CLOSE, _M_OPEN, _M_CLOSE = "", "", "", ""
_PRIVATE = re.compile("[--]")
_TOKEN = re.compile("([])([-]+)([])")
_RUN = re.compile("[-]+(?:[ \t]*[-]+)*")
_ANY_ID = re.compile(r"(?<![\w-])SOR-2026-08-P\d{3}-S\d{3}(?![\w-])")
_ANY_AUX = re.compile(r"(?<![\w-])AUX-\d+(?![\w-])")
_AUX_BRACKET = re.compile(r"\s*\[(AUX-\d+)\](?:\([^)]+\))?")
_GROUP_ONLY_TOKENS = re.compile(
    r"\[\s*[-]+(?:(?:\s*[,;/]\s*|\s+(?:y|and|e|et)\s+|\s+)[-]+)*"
    r"\s*[,;/]?\s*\]")
# Enlace o imagen Markdown escritos por el modelo, en cualquier forma de destino: con o sin espacios, entre <>, con
# titulo ("t", 't' o (t)). Se sustituyen por su texto; los de codigos de recuperacion los trata link_token.
_MD_LINK = re.compile(r"(!?)\[([^\[\]\n]*)\]\(\s*(?:<[^<>\n]*>|(?:[^()\s]|\([^()\s]*\))*)"
                      r"(?:\s+(?:\"[^\"\n]*\"|'[^'\n]*'|\([^()\n]*\)))?\s*\)")
_CODE_ID = re.compile(r"^\s*(?:SOR-2026-08-P\d{3}-S\d{3}|KUN-[A-Za-z0-9_-]+|CHK-[A-Za-z0-9_-]+|AUX-\d+)\s*$")
_BARE_URL = re.compile(r"\b(https?|ftp|www)(:|\.)(?=\S)", re.IGNORECASE)
_SENT_END = re.compile(r"(?<=[.!?])\s+(?=[A-ZÁÉÍÓÚÑ¿¡(«\"“])|\n+")
_PAGE_NEAR = r"(?:p[áa]g(?:ina)?\.?|page|p\.)\s*{n}\b"

LABELS = {
    "es": {"page": "Pág.", "pages": "Págs.", "pdf": "PDF", "open": "Abrir {doc}, pág. {n}", "no_link": "sin enlace verificable",
           "doc": "Documento"},
    "en": {"page": "Page", "pages": "Pages", "pdf": "PDF", "open": "Open {doc}, page {n}", "no_link": "no verifiable link",
           "doc": "Document"},
}


def enabled():
    """Interruptor de reversion: ADA_CITATION_UI=0 vuelve al renderizado anterior (sin enlaces ni pildoras)."""
    return os.environ.get("ADA_CITATION_UI", "1").strip() != "0"


def _lab(lang):
    return LABELS.get(lang if lang in LABELS else "es")


def plain_text_html(text, label=None):
    """Texto escrito por el usuario como HTML inerte, para st.markdown(..., unsafe_allow_html=True).

    Se escapa todo y se emite en un unico bloque HTML de una sola linea (los saltos pasan a <br>): Markdown no procesa
    el contenido de un bloque HTML, asi que ni enlaces, ni imagenes, ni formulas, ni HTML del usuario se interpretan.
    No depende de ADA_CITATION_UI: es una garantia de seguridad, no parte de la UI de citas."""
    body = html.escape(str(text if text is not None else ""), quote=True)
    body = body.replace("\r\n", "\n").replace("\r", "\n").replace("\n", "<br>")
    head = f"<strong>{html.escape(str(label), quote=True)}:</strong> " if label else ""
    return f'<div class="user-text">{head}{body}</div>'


def _enc(n):
    return "".join(chr(0xE010 + int(d)) for d in str(n))


def _dec(s):
    return int("".join(str(ord(c) - 0xE010) for c in s))


def valid_page(value):
    """Pagina entera positiva o None (nunca se inventa una pagina)."""
    try:
        n = int(value)
    except (TypeError, ValueError):
        return None
    return n if n > 0 else None


def _safe_https(url, hosts):
    if not isinstance(url, str) or not url.strip():
        return None
    try:
        u = urllib.parse.urlsplit(url.strip())
    except ValueError:
        return None
    if u.scheme != "https" or u.username or u.password or u.port not in (None, 443):
        return None
    if (u.hostname or "").lower() not in hosts or any(c in url for c in "\"'<> \t\r\n\\"):
        return None
    return u


def sor_page_url(page, source_url=None):
    """URL del PDF oficial en la pagina indicada; solo con base de la lista blanca y pagina valida."""
    n = valid_page(page)
    if n is None:
        return None
    u = _safe_https(source_url, SOR_PDF_HOSTS) if source_url else None
    base = (urllib.parse.urlunsplit((u.scheme, u.netloc, u.path, "", "")) if u and u.path.lower().endswith(".pdf")
            else SOR_PDF_URL)
    return f"{base}#page={n}"


def concrete_document_url(url):
    """URL de una norma complementaria solo si es un documento concreto (PDF, o noticia individual) de un dominio
    permitido; las paginas de categoria o portada (p. ej. ijf.org/ijf/documents/3) devuelven None."""
    u = _safe_https(url, COMPLEMENTARY_HOSTS)
    if u is None:
        return None
    path = u.path or "/"
    if path.lower().endswith(".pdf") or re.fullmatch(r"/news/show/[A-Za-z0-9_-]+/?", path):
        return urllib.parse.urlunsplit((u.scheme, u.netloc, u.path, u.query, u.fragment))
    return None


# M12b: palabras de articulo al inicio de un identificador ("Art.", "Article", "Artículo", repetidas o no). El
# corpus mezcla "Article 18.1.4" y "7.1" en article_id: la etiqueta canonica es siempre "Art. <numero>".
_ART_WORD = r"(?:art(?:[íi]culo|icle)?s?\.?)(?![^\W\d_])"
_ART_PREFIX = re.compile(r"^\s*(?:" + _ART_WORD + r"\s*)+", re.IGNORECASE)
# Texto del modelo: "Art. Article 18.1.4" / "Art. Artículo 18.1.4" -> "Article 18.1.4" / "Artículo 18.1.4" (la
# mencion la traduce despues display_mention).
_ART_DUP = re.compile(r"\bArt\.?\s+(?=(?:Articles?|Art[íi]culos?)\b)", re.IGNORECASE)


def article_ref(article_id):
    """Etiqueta canonica de un identificador de articulo: "Article 18.1.4", "Art. Article 18.1.4", "Artículo
    18.1.4" y "18.1.4" -> "Art. 18.1.4". Vacio si no hay numero ni identificador."""
    raw = str(article_id or "").strip()
    core = _ART_PREFIX.sub("", raw).strip() if raw else ""
    return f"Art. {core}" if core else ""


def collapse_article_prefix(text):
    """Quita el "Art." que precede a una mencion que ya nombra el articulo ("Art. Artículo 7" -> "Artículo 7")."""
    return _ART_DUP.sub("", str(text or ""))


# Identificador de articulo ya sin palabra previa y en minusculas: "15", "2.7.1", "f1.3.1". "GENERAL" o un titulo no.
_ART_CORE = re.compile(r"^[a-z]?\d+(?:\.\d+)*$")


def article_key(label):
    """Clave canonica de articulo de una etiqueta ("Art. 15", "Article 15" y "15" -> "15"). None si la etiqueta no es
    un identificador de articulo (GENERAL, titulos, ...): esas nunca se agrupan."""
    core = _ART_PREFIX.sub("", str(label or "")).strip().lower()
    return core if _ART_CORE.match(core) else None


def article_label(citation):
    raw = str(citation.get("article_id") or "").strip()
    if not raw:
        raw = str(citation.get("title") or "").strip()
    lab = article_ref(raw) if _ART_PREFIX.match(raw) else raw
    return (lab[:60].rsplit(" ", 1)[0] + "…") if len(lab) > 60 else lab


def build_targets(citations, evidence=()):
    """Destinos verificados por identificador SOR: citas certificadas de la respuesta y, como respaldo, los pasajes
    primarios certificados entregados al modelo (item['evidence']). Sin pagina valida no hay destino."""
    out = {}
    for c in list(citations or []) + list(evidence or ()):
        if not isinstance(c, dict):
            continue
        pid = str(c.get("passage_id") or "").strip()
        if not SOR_ID.match(pid) or pid in out:
            continue
        page = valid_page(c.get("page_number") if c.get("page_number") is not None
                          else c.get("page", c.get("pdf_page_index")))
        url = sor_page_url(page, c.get("source_url"))
        if url is None:
            continue
        out[pid] = {"page": page, "url": url, "label": article_label(c),
                    "title": str(c.get("title") or ""), "quote": str(c.get("exact_quote") or "")}
    return out


def build_complementary(entries):
    """entries: iterable de dicts {id, name, url, is_clickable} (resolucion del RRM). Devuelve id -> {name, url|None}."""
    out = {}
    for e in entries or ():
        if not isinstance(e, dict):
            continue
        cid = str(e.get("id") or "").strip()
        if not COMP_ID.match(cid):
            continue
        url = concrete_document_url(e.get("url")) if e.get("is_clickable", True) else None
        out[cid] = {"name": str(e.get("name") or cid), "url": url}
    return out


_INDEX = {"loaded": False, "idx": None}


def default_reference_check(mention, passage_id):
    """True si el Nivel 1 (reference_integrity, solo lectura) confirma la mencion frente al pasaje citado."""
    if not _INDEX["loaded"]:
        _INDEX["loaded"] = True
        try:
            import reference_integrity as R
            _INDEX["idx"] = R.default_index()
        except Exception:  # sin indice no se enlazan menciones (se siguen resaltando y enlazando los distintivos)
            _INDEX["idx"] = None
    idx = _INDEX["idx"]
    if idx is None:
        return False
    try:
        res = idx.check(mention, cited_ids=[passage_id])
    except Exception:
        return False
    return bool(res) and res[0].get("veredicto") in OK_VERDICTS


def _mentions(text):
    """Menciones normativas del texto limpio con el extractor del Nivel 1 (excluye cifras, fechas, pesos, paginas)."""
    try:
        import reference_integrity as R
    except Exception:
        return []
    refs, _ = R.extract_references(text)
    out = []
    for r in refs:
        if r.kind == "CLAUSULA":
            continue
        start = r.start
        if r.prefix:
            m = re.search(rf"(?i)\b{re.escape(r.prefix)}\s*(?:n\.?\s?[º°o]\s*)?$", text[:r.start])
            if m:
                start = m.start()
        out.append((start, r.end))
    return out


_EN_ARTICLE = re.compile(r"^Articles?\b", re.IGNORECASE)


def display_mention(mention, lang="es"):
    """Mencion tal como se muestra: en espanol, "Article 6.4.2" -> "Artículo 6.4.2" ("Articles" -> "Artículos").
    Solo cambia la palabra inicial; el numero, el destino y la verificacion no cambian."""
    if lang != "es":
        return mention
    return _EN_ARTICLE.sub(lambda m: "Artículos" if m.group(0).lower().endswith("s") else "Artículo", mention)


def render_rich_text(raw_text, targets, complementary=None, lang="es", reference_check=default_reference_check,
                     auxiliary=None):
    """HTML seguro de un campo de la respuesta con referencias resaltadas y enlaces verificados."""
    if not raw_text or not isinstance(raw_text, str):
        return ""
    L = _lab(lang)
    complementary = complementary or {}
    auxiliary = auxiliary or {}
    text = collapse_article_prefix(_PRIVATE.sub("", raw_text))   # M12b: sin "Art. Artículo ..."
    items = []

    def link_token(ident, _url_in_text):  # la URL del texto se ignora siempre
        if ident in targets:
            items.append(("cite", ident))
        elif ident in complementary:
            items.append(("comp", ident))
        elif ident in auxiliary:
            items.append(("aux", ident))
        else:
            return None
        return f"{_C_OPEN}{_enc(len(items) - 1)}{_C_CLOSE}"

    # D1: enlaces e imagenes Markdown del modelo -> solo su texto, ANTES de limpiar (el limpiador no los trata y su
    # paso de puntuacion pegaria el "!" de las imagenes). Los de codigos de recuperacion siguen intactos para link_token.
    text = _MD_LINK.sub(lambda m: m.group(0) if _CODE_ID.match(m.group(2)) else m.group(2), text)
    # Identificadores fuera de un corchete propio ("[SOR-A, SOR-B]", "[SOR-A, pág. 12]", "(SOR-A)"): se aíslan como
    # "[SOR-A]" o "[AUX-n]" para que reciban el mismo tratamiento (distintivo verificado o eliminación) y no queden visibles.
    text = _ANY_ID.sub(lambda m: m.group(0) if (m.string[m.start() - 1:m.start()] == "[" and
                                                m.string[m.end():m.end() + 1] == "]") else f"[{m.group(0)}]", text)
    text = _ANY_AUX.sub(lambda m: m.group(0) if (m.string[m.start() - 1:m.start()] == "[" and
                                                 m.string[m.end():m.end() + 1] == "]") else f"[{m.group(0)}]", text)

    def _replace_aux(m):
        mark = link_token(m.group(1), None)
        return f" {mark}" if mark else ""

    text = _AUX_BRACKET.sub(_replace_aux, text)
    cleaned = clean_presentation_text(text, link_token=link_token)
    # Restos de agrupaciones de codigos: "[ T, T]" -> "T T"; "[, ]" -> ""; "( T)" / "[ T, pág. 12]" sin espacio inicial.
    cleaned = re.sub(r"([(\[])\s+(?=)", r"\1", cleaned)
    cleaned = re.sub(r"\[\s*(?:[,;/]|(?:y|and|e|et)\s)\s*", "[", cleaned)
    cleaned = re.sub(r"(?<=)\s*(?:[,;/]|\s(?:y|and|e|et))\s*\]", "]", cleaned)
    cleaned = _GROUP_ONLY_TOKENS.sub(lambda m: " ".join(t.group(0) for t in _TOKEN.finditer(m.group(0))), cleaned)
    cleaned = re.sub(r"\s*\[[\s,;/]*(?:(?:y|and|e|et)[\s,;/]*)?\]", "", cleaned)

    # Menciones normativas -> marcador con su cita asociada (bloque de citas siguiente en la frase, si no el anterior).
    cite_pos = [(m.start(), m.end(), _dec(m.group(2))) for m in _TOKEN.finditer(cleaned) if m.group(1) == _C_OPEN]
    bounds = [0] + [m.end() for m in _SENT_END.finditer(cleaned)] + [len(cleaned) + 1]

    def sentence_of(pos):
        for a, b in zip(bounds, bounds[1:]):
            if a <= pos < b:
                return a, b
        return 0, len(cleaned) + 1

    def block(tokens, first):
        run = [first]
        for t in tokens[tokens.index(first) + 1:]:
            if cleaned[run[-1][1]:t[0]].strip(" \t,;") == "":
                run.append(t)
            else:
                break
        return run

    pieces, last = [], 0
    for a, b in _mentions(cleaned):
        sa, sb = sentence_of(a)
        after = [t for t in cite_pos if b <= t[0] < sb]
        before = [t for t in cite_pos if sa <= t[0] < a]
        cands = block(cite_pos, after[0]) if after else (block(cite_pos, before[-1]) if before else [])
        url = title = None
        mention = cleaned[a:b]
        for _, _, k in cands:
            kind, ident = items[k]
            if kind == "cite" and reference_check and reference_check(mention, ident):
                url = targets[ident]["url"]
                title = L["open"].format(doc=SOR_DOC_LABEL, n=targets[ident]["page"])
                break
        items.append(("mention", mention, url, title))
        pieces.append(cleaned[last:a])
        pieces.append(f"{_M_OPEN}{_enc(len(items) - 1)}{_M_CLOSE}")
        last = b
    pieces.append(cleaned[last:])
    marked = "".join(pieces)

    # Distintivos consecutivos hacia la misma pagina: uno solo.
    def dedupe_run(m):
        seen, keep = set(), []
        for t in _TOKEN.finditer(m.group(0)):
            kind, ident = items[_dec(t.group(2))]
            if kind == "cite":
                key = targets[ident]["url"]
            elif kind == "aux":
                key = ("aux", auxiliary[ident]["doc_id"], auxiliary[ident]["page"])
            else:
                key = ("comp", ident)
            if key not in seen:
                seen.add(key)
                keep.append(t.group(0))
        return " ".join(keep)

    marked = _RUN.sub(dedupe_run, marked)
    safe = sanitize_presentation_html(marked)
    # URL sueltas del modelo: <wbr> parte el esquema en dos nodos de texto y el Markdown de Streamlit no las
    # autoenlaza (una entidad como &#58; no basta: se decodifica antes del autoenlace). El texto visible no cambia.
    safe = _BARE_URL.sub(lambda m: f"{m.group(1)}<wbr>{m.group(2)}", safe)
    # D1: cualquier corchete que quede en el texto del modelo se emite como entidad. El Markdown de Streamlit no
    # reconoce "&#91;" como apertura de enlace o imagen, asi que ninguna forma de [texto](destino) que haya escapado
    # al filtro anterior puede crear un enlace. Se hace antes de expandir los marcadores: los enlaces del renderizador
    # (HTML propio, sin corchetes) no se ven afectados. El texto visible no cambia.
    safe = safe.replace("[", "&#91;").replace("]", "&#93;")

    def render_token(m):
        it = items[_dec(m.group(2))]
        if it[0] == "mention":
            _, mention, url, title = it
            mention = display_mention(mention, lang)  # solo el texto visible; la comprobacion ya usó el original
            if url:
                return (f'<a class="ijf-ref" href="{html.escape(url, quote=True)}" target="_blank" '
                        f'rel="noopener noreferrer" title="{html.escape(title, quote=True)}">{html.escape(mention)}</a>')
            return f'<span class="ijf-ref">{html.escape(mention)}</span>'
        if it[0] == "cite":
            tg = targets[it[1]]
            near = safe[max(0, m.start() - 48):m.start()] + " " + safe[m.end():m.end() + 24]
            shown = L["pdf"] if re.search(_PAGE_NEAR.format(n=tg["page"]), near, re.IGNORECASE) else f'{L["page"]} {tg["page"]}'
            title = L["open"].format(doc=SOR_DOC_LABEL, n=tg["page"])
            return (f'<a class="ijf-cite-badge" href="{html.escape(tg["url"], quote=True)}" target="_blank" '
                    f'rel="noopener noreferrer" title="{html.escape(title, quote=True)}">📄 {html.escape(shown)}</a>')
        if it[0] == "aux":
            au = auxiliary[it[1]]
            return (f'<span class="ijf-cite-badge ijf-cite-aux" '
                    f'title="{html.escape(au["title"], quote=True)}">📘 {html.escape(au["label"])}</span>')
        comp = complementary[it[1]]
        if comp["url"]:
            return (f'<a class="ijf-cite-badge ijf-cite-comp" href="{html.escape(comp["url"], quote=True)}" '
                    f'target="_blank" rel="noopener noreferrer">📘 {html.escape(comp["name"])}</a>')
        return (f'<span class="ijf-cite-badge ijf-cite-nolink" title="{html.escape(L["no_link"], quote=True)}">'
                f'📘 {html.escape(comp["name"])}</span>')

    return _TOKEN.sub(render_token, safe)


def build_citation_pills(citations, lang="es"):
    """Pildoras de las citas certificadas de la respuesta: una por (articulo, pagina), sin inventar pagina."""
    L = _lab(lang)
    out, seen, groups = [], {}, {}
    for c in citations or []:
        if not isinstance(c, dict):
            continue
        pid = str(c.get("passage_id") or "").strip()
        if not SOR_ID.match(pid):
            continue
        art_label = article_label(c)
        label = art_label or pid.split("-")[-2]
        page = valid_page(c.get("page_number") if c.get("page_number") is not None else c.get("page"))
        url = sor_page_url(page, c.get("source_url"))
        source = str(url or c.get("source_url") or PRIMARY_DOC_ID).split("#")[0]
        akey = article_key(art_label)   # la etiqueta de respaldo "P180" (sin articulo) nunca es articulo
        key = (source, akey or label.lower(), page)
        if key in seen:
            # Mismo articulo escrito de otra forma ("15" / "Article 15"): una pildora, con la etiqueta "Art. ...".
            prev = seen[key]
            if akey and not prev["label"].lower().startswith("art") and label.lower().startswith("art"):
                prev["label"] = label
                prev["text"] = f"📍 {label} · {L['page']} {page}" if page else f"📍 {label}"
            continue
        text = f"📍 {label} · {L['page']} {page}" if page else f"📍 {label}"
        quote = str(c.get("exact_quote") or "").strip()
        snippet = str(c.get("text_snippet") or quote).strip()
        help_txt = f"{L['doc']}: {SOR_DOC_LABEL}" + (f" — {snippet[:220]}" if snippet else "")
        pill = {"passage_id": pid, "doc_id": PRIMARY_DOC_ID, "label": label, "page": page, "text": text,
                "help": help_txt, "quote": quote, "doc": SOR_DOC_LABEL, "url": url, "is_auxiliary": False}
        seen[key] = pill
        out.append(pill)
        if akey and page:
            groups.setdefault((source, akey), []).append(pill)
    return _merge_page_ranges(out, groups, L)


def _merge_page_ranges(pills, groups, L):
    """Un mismo articulo canonico de la misma fuente en paginas contiguas -> una pildora "Págs. a–b" que abre la
    primera pagina. Con hueco (42 y 44) siguen separadas; incisos distintos o etiquetas no-articulo no se agrupan."""
    drop = set()
    for members in groups.values():
        members = sorted(members, key=lambda p: p["page"])
        runs = [[members[0]]]
        for p in members[1:]:
            if p["page"] == runs[-1][-1]["page"] + 1:
                runs[-1].append(p)
            else:
                runs.append([p])
        for run in runs:
            if len(run) < 2:
                continue
            head, first, last = min(run, key=pills.index), run[0], run[-1]["page"]
            label = next((p["label"] for p in run if p["label"].lower().startswith("art")), first["label"])
            merged = dict(first, label=label, pages=[p["page"] for p in run],
                          text=f"📍 {label} · {L['pages']} {first['page']}–{last}")
            pills[pills.index(head)] = merged
            drop.update(id(p) for p in run if p is not head)
    return [p for p in pills if id(p) not in drop]


def _corpus_documents(root=None):
    """Mapa {doc_id: doc_dict} desde config/corpus_manifest.json; tolera entornos sin manifiesto en disco."""
    try:
        import corpus_manifest as _cm
    except ImportError:
        try:
            from src import corpus_manifest as _cm
        except ImportError:
            return {}
    try:
        data = _cm.load_manifest(_cm.manifest_path(root)) if root else _cm.load_manifest()
        out = {}
        for d in data.get("documents") or []:
            did = d.get("doc_id")
            if did:
                entry = dict(d)
                entry["abs_path"] = _cm.document_path(d, root)
                out[did] = entry
        return out
    except Exception:
        return {}


def resolve_document_entry(doc_id=None, root=None):
    """Resuelve metadatos y ruta local en disco de un documento del manifiesto oficial."""
    did = doc_id or PRIMARY_DOC_ID
    docs = _corpus_documents(root)
    doc = docs.get(did) or docs.get(PRIMARY_DOC_ID) or {}
    resolved_id = doc.get("doc_id") or did
    is_primary = (resolved_id == PRIMARY_DOC_ID)
    return {
        "doc_id": resolved_id,
        "title": doc.get("title") or (SOR_DOC_LABEL if is_primary else resolved_id),
        "badge": doc.get("badge") or ("SOR 2026" if is_primary else resolved_id),
        "path": doc.get("abs_path") or "",
        "url": SOR_PDF_URL if is_primary else "",
        "authority_level": int(doc.get("authority_level") or (1 if is_primary else 2)),
    }


def role_display_label(role=None, authority_level=None, lang="es"):
    """Etiqueta legible del rol documental oficial del manifiesto (M10b/M10c/M10d)."""
    lang_key = "en" if lang == "en" else "es"
    code = str(role or "").strip().upper()
    if not code and authority_level is not None:
        code = _level_role_code(authority_level)
    return ROLE_LABELS[lang_key].get(code, "")


def _level_role_code(level):
    """Rol de un nivel de autoridad segun la tabla unica del manifiesto (corpus_manifest.level_role, M10b)."""
    try:
        import corpus_manifest as _cm
    except ImportError:
        try:
            from src import corpus_manifest as _cm
        except ImportError:
            return ""
    try:
        return str((_cm.level_role(level) or {}).get("role") or "")
    except Exception:  # noqa: BLE001 - sin manifiesto valido no hay etiqueta de rol
        return ""


def strip_aux_marks(text):
    """Retira marcas crudas [AUX-n] residuales cuando el renderizado enriquecido no aplica (ADA_CITATION_UI=0)."""
    if not text or not isinstance(text, str):
        return ""
    cleaned = _AUX_BRACKET.sub("", text)
    cleaned = re.sub(r"\s*\[[\s,;/]*(?:(?:y|and|e|et)[\s,;/]*)?\]", "", cleaned)
    return cleaned.strip()


def _aux_doc_short_label(doc_id, fallback_title, lang="es"):
    lang_key = "en" if lang == "en" else "es"
    if doc_id in _AUX_SHORT_NAMES:
        return _AUX_SHORT_NAMES[doc_id][lang_key]
    return (fallback_title or doc_id or "Doc").strip()[:28]


def _aux_ref_cited_in_text(text, aux_ref):
    if not text or not aux_ref:
        return False
    return bool(re.search(rf"(?<![\w-]){re.escape(str(aux_ref).strip())}(?![\w-])", text))


def _page_cited_in_text(text, page, doc_title):
    """Detecta si el texto cita explicitamente la guia/documento junto a la pagina N (respaldo textual sin V4)."""
    if not text or not page:
        return False
    low = text.lower()
    p_re = rf"(?:p[aá]g(?:ina)?\.?|page|p\.)\s*{int(page)}\b"
    if not re.search(p_re, low):
        return False
    if any(k in low for k in ("guía explicativa", "guia explicativa", "guía arbitral", "guia arbitral",
                              "explanatory guide")):
        return bool(re.search(rf"(?:gu[ií]a|guide|doctrina|comisi[oó]n)[^.\n]{{0,60}}{p_re}", low))
    title_tok = (doc_title or "").lower().split("(")[0].strip()
    return bool(title_tok and title_tok in low)


def build_auxiliary_targets(auxiliary_context, lang="es", root=None):
    """Mapa aux_ref ('AUX-1'...) -> metadatos para convertir marcas [AUX-n] del texto en distintivos limpios."""
    if not auxiliary_context:
        return {}
    L = _lab(lang)
    docs = _corpus_documents(root)
    out = {}
    for aux in auxiliary_context:
        if not isinstance(aux, dict):
            continue
        ref = str(aux.get("aux_ref") or "").strip()
        if not AUX_ID.match(ref) or ref in out:
            continue
        doc_id = str(aux.get("doc_id") or "").strip()
        doc_meta = docs.get(doc_id) or {}
        doc_title = doc_meta.get("title") or aux.get("document_title") or doc_id
        short_label = _aux_doc_short_label(doc_id, doc_title, lang=lang)
        role_lbl = role_display_label(aux.get("role"), aux.get("authority_level"), lang=lang)
        origin = role_lbl or short_label
        pages = [valid_page(p) for p in (aux.get("pages") or [])]
        pages = [p for p in pages if p is not None]
        first_page = pages[0] if pages else None
        badge_label = f"{origin} · {L['page']} {first_page}" if first_page else origin
        heading = str(aux.get("heading") or "").strip()
        title_attr = f"{doc_title} ({origin})" + (f" — {heading[:140]}" if heading else "")
        out[ref] = {
            "aux_ref": ref,
            "doc_id": doc_id,
            "role": str(aux.get("role") or ""),
            "role_label": role_lbl,
            "short_label": short_label,
            "label": badge_label,
            "page": first_page,
            "title": title_attr,
            "doc": doc_title,
        }
    return out


def resolve_citation_pills(citations_list, trazabilidad=None, evidence_entries=None, lang="es"):
    """Garantiza las pildoras del SOR verificado enriqueciendo cadenas o citas sin metadatos desde trazabilidad."""
    L = _lab(lang)
    by_pid = {}
    for kun in trazabilidad or []:
        if not isinstance(kun, dict):
            continue
        pid = str(kun.get("id_conocimiento") or "").strip()
        if not SOR_ID.match(pid):
            continue
        raw_page = kun.get("pdf_page_index") if kun.get("pdf_page_index") is not None else kun.get("page")
        art = kun.get("article_id") or str(kun.get("referencia_especifica") or "").split("(")[0].strip()
        by_pid[pid] = {
            "passage_id": pid,
            "article_id": art,
            "title": kun.get("titulo") or "",
            "page_number": valid_page(raw_page),
            "exact_quote": str(kun.get("exact_quote") or "").strip(),
            "text_snippet": str(kun.get("contenido_traduccion") or kun.get("contenido_original") or "").strip()[:220],
            "source_url": kun.get("source_url"),
        }
    for ev in evidence_entries or []:
        if not isinstance(ev, dict):
            continue
        pid = str(ev.get("passage_id") or "").strip()
        if not SOR_ID.match(pid) or pid in by_pid:
            continue
        by_pid[pid] = {
            "passage_id": pid,
            "article_id": ev.get("article_label") or "",
            "title": ev.get("title") or "",
            "page_number": valid_page(ev.get("page_number")),
            "exact_quote": str(ev.get("exact_quote") or "").strip(),
            "text_snippet": str(ev.get("quote") or "").strip()[:220],
            "source_url": ev.get("source_url"),
        }

    enriched = []
    for c in citations_list or []:
        if isinstance(c, dict):
            pid = str(c.get("passage_id") or "").strip()
            meta = by_pid.get(pid)
            if meta:
                merged = dict(meta)
                merged.update({k: v for k, v in c.items() if v not in (None, "")})
                enriched.append(merged)
            else:
                enriched.append(c)
        elif isinstance(c, str):
            pid = c.strip()
            if pid in by_pid:
                enriched.append(by_pid[pid])

    pills = build_citation_pills(enriched, lang=lang)
    if not pills and by_pid:
        pills = build_citation_pills(list(by_pid.values()), lang=lang)

    # Normaliza etiqueta sin articulo real ("P180" -> chip limpio "📄 Pág. 180").
    out, seen_pages = [], set()
    for p in pills:
        item = dict(p)
        pid_page_token = item["passage_id"].split("-")[-2] if "-" in item["passage_id"] else ""
        if item["label"] == pid_page_token and item["page"]:
            item["text"] = f"📄 {L['page']} {item['page']}"
            key = ("_page_only_", item["page"])
        else:
            key = (item["label"].lower(), item["page"])
        if key in seen_pages:
            continue
        seen_pages.add(key)
        out.append(item)
    return out


def build_auxiliary_pills(auxiliary_context, lang="es", root=None, cited_text=""):
    """Pildoras diferenciadas para pasajes auxiliares respaldados por role/aux_ref o documento del manifiesto."""
    if not auxiliary_context:
        return []
    L = _lab(lang)
    docs = _corpus_documents(root)
    quoted_items = [a for a in auxiliary_context if isinstance(a, dict) and a.get("quoted") is True]
    candidates = quoted_items
    if not candidates and cited_text:
        candidates = [
            a for a in auxiliary_context
            if isinstance(a, dict) and (
                _aux_ref_cited_in_text(cited_text, a.get("aux_ref"))
                or any(
                    _page_cited_in_text(cited_text, valid_page(p), a.get("document_title", ""))
                    for p in (a.get("pages") or [])
                )
            )
        ]

    out, seen = [], set()
    ordered = sorted(candidates, key=lambda a: int(a.get("authority_level") or 9))
    for aux in ordered:
        doc_id = str(aux.get("doc_id") or "").strip()
        if not doc_id or doc_id == PRIMARY_DOC_ID:
            continue
        doc_meta = docs.get(doc_id) or {}
        doc_title = doc_meta.get("title") or aux.get("document_title") or doc_id
        short_label = _aux_doc_short_label(doc_id, doc_title, lang=lang)
        role_code = str(aux.get("role") or "").strip()
        role_lbl = role_display_label(role_code, lang=lang) if role_code else ""
        origin_label = role_lbl or short_label
        heading = str(aux.get("heading") or "").strip()
        aux_ref = str(aux.get("aux_ref") or "").strip()
        pages = [valid_page(p) for p in (aux.get("pages") or [])]
        pages = [p for p in pages if p is not None] or [None]
        for page in pages:
            key = (doc_id, page)
            if key in seen:
                continue
            seen.add(key)
            text = f"📘 {origin_label} · {L['page']} {page}" if page else f"📘 {origin_label}"
            ref_tag = f" [{aux_ref}]" if aux_ref else ""
            help_txt = f"{L['doc']}: {doc_title}{ref_tag}" + (f" — {heading[:160]}" if heading else "")
            out.append({
                "passage_id": str(aux.get("passage_id") or doc_id),
                "aux_ref": aux_ref,
                "role": role_code,
                "doc_id": doc_id,
                "label": origin_label,
                "page": page,
                "text": text,
                "help": help_txt,
                "quote": "",
                "doc": doc_title,
                "doc_path": doc_meta.get("abs_path") or "",
                "badge": doc_meta.get("badge") or origin_label,
                "url": "",
                "authority_level": int(aux.get("authority_level") or 2),
                "is_auxiliary": True,
            })
    return out


def render_pills(st, pills, key, title, on_select):
    """Dibuja las pildoras con Streamlit ('st' se recibe para que el modulo no dependa de Streamlit al importarse).
    Cada pildora es un boton (sin pagina: deshabilitado); al pulsarla se llama on_select(pildora)."""
    if not pills:
        return
    sor_pills = [p for p in pills if not p.get("is_auxiliary")]
    aux_pills = [p for p in pills if p.get("is_auxiliary")]
    with st.container(key=key):
        st.markdown(f'<div class="citation-title-label">{html.escape(title)}</div>', unsafe_allow_html=True)
        if sor_pills:
            cols = st.columns(min(len(sor_pills), 4))
            for k, pill in enumerate(sor_pills):
                with cols[k % len(cols)]:
                    if st.button(pill["text"], key=f"{key}_{k}", help=pill["help"], use_container_width=True,
                                 disabled=pill["page"] is None):
                        on_select(pill)
        if aux_pills:
            with st.container(key=f"{key}_aux"):
                acols = st.columns(min(len(aux_pills), 4))
                for k, pill in enumerate(aux_pills):
                    with acols[k % len(acols)]:
                        if st.button(pill["text"], key=f"{key}_aux_{k}", help=pill["help"], use_container_width=True,
                                     disabled=pill["page"] is None):
                            on_select(pill)


# Estilos (tokens de tema en claro y oscuro; los usa app.py).
THEME_VARS_LIGHT = """
        --ijf-ref-color: #1d4ed8;
        --ijf-ref-bg: rgba(37, 99, 235, 0.08);
        --ijf-ref-border: rgba(37, 99, 235, 0.35);
        --ijf-ref-hover-bg: rgba(37, 99, 235, 0.16);
        --ijf-ref-aux-color: #92400e;
        --ijf-ref-aux-bg: rgba(217, 119, 6, 0.10);
        --ijf-ref-aux-border: rgba(217, 119, 6, 0.42);
        --ijf-ref-aux-hover-bg: rgba(217, 119, 6, 0.18);
"""
THEME_VARS_DARK = """
        --ijf-ref-color: #93c5fd;
        --ijf-ref-bg: rgba(96, 165, 250, 0.14);
        --ijf-ref-border: rgba(147, 197, 253, 0.40);
        --ijf-ref-hover-bg: rgba(96, 165, 250, 0.26);
        --ijf-ref-aux-color: #fcd34d;
        --ijf-ref-aux-bg: rgba(251, 191, 36, 0.14);
        --ijf-ref-aux-border: rgba(252, 211, 77, 0.40);
        --ijf-ref-aux-hover-bg: rgba(251, 191, 36, 0.24);
"""
CSS = """
    .ijf-ref {
        color: var(--ijf-ref-color) !important;
        font-weight: 600;
        background: var(--ijf-ref-bg);
        border-radius: 4px;
        padding: 0 3px;
    }
    a.ijf-ref {
        text-decoration: underline !important;
        text-decoration-thickness: 1px;
        text-underline-offset: 2px;
        cursor: pointer;
    }
    a.ijf-ref:hover { background: var(--ijf-ref-hover-bg); }
    .ijf-cite-badge {
        display: inline-block;
        font-size: 0.74rem;
        font-weight: 600;
        line-height: 1.35;
        padding: 0 7px;
        margin: 0 2px;
        border: 1px solid var(--ijf-ref-border);
        border-radius: 9999px;
        color: var(--ijf-ref-color) !important;
        background: var(--ijf-ref-bg);
        text-decoration: none !important;
        white-space: nowrap;
        vertical-align: 1px;
    }
    a.ijf-cite-badge:hover { background: var(--ijf-ref-hover-bg); }
    .ijf-cite-aux {
        border-color: var(--ijf-ref-aux-border) !important;
        color: var(--ijf-ref-aux-color) !important;
        background: var(--ijf-ref-aux-bg) !important;
        cursor: help;
    }
    .ijf-cite-nolink { cursor: help; border-style: dashed; }
    div[class*="st-key-ijf_cit_pills"] div[data-testid="stButton"] button {
        border: 1px solid var(--ijf-ref-border) !important;
        border-radius: 9999px !important;
        background: var(--ijf-ref-bg) !important;
        color: var(--ijf-ref-color) !important;
        font-size: 0.8rem !important;
        padding: 0.2rem 0.7rem !important;
        min-height: 0 !important;
        opacity: 1 !important;
    }
    div[class*="st-key-ijf_cit_pills"] div[data-testid="stButton"] button:hover {
        background: var(--ijf-ref-hover-bg) !important;
    }
    div[class*="st-key-ijf_cit_pills"] div[data-testid="stButton"] button p { font-size: 0.8rem !important; }
    div[class*="st-key-ijf_cit_pills"][class*="_aux"] div[data-testid="stButton"] button {
        border: 1px solid var(--ijf-ref-aux-border) !important;
        background: var(--ijf-ref-aux-bg) !important;
        color: var(--ijf-ref-aux-color) !important;
    }
    div[class*="st-key-ijf_cit_pills"][class*="_aux"] div[data-testid="stButton"] button:hover {
        background: var(--ijf-ref-aux-hover-bg) !important;
    }
"""
