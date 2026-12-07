"""Tests offline del hit M10d: retirada del monkey-patch de concurrencia en app.py, renderizado de escenarios
(CONTRAST/CONDITIONAL) y resolucion de marcas [AUX-n] / pildoras por role y aux_ref."""

import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC = os.path.join(ROOT, "src")
if SRC not in sys.path:
    sys.path.insert(0, SRC)
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import answer_presentation as AP
import citation_render as C

P168 = "SOR-2026-08-P168-S188"
NO_REG_ES = "Los documentos oficiales recuperados no contienen una regulación expresa para este supuesto."


def _app_src():
    with open(os.path.join(ROOT, "app.py"), encoding="utf-8") as fh:
        return fh.read()


def test_app_removes_analyze_situation_monkey_patch_and_reads_res_directly():
    src = _app_src()
    assert "_capture_ada_aux" not in src
    assert "engine.ada.analyze_situation =" not in src
    assert "res = engine.query(query_to_run, language=lang)" in src
    assert '"auxiliary_context": res.get("auxiliary_context") or []' in src


def test_scenarios_view_supported_and_unsupported_branches_bilingual():
    struct = {
        "answer_mode": "UNIFIED",
        "query_shape": {"type": "CONTRAST", "branches": ["Supuesto A", "Supuesto B"]},
        "summary": "La respuesta depende del supuesto: Supuesto A, Supuesto B. Ver el análisis por escenarios.",
        "scenarios": [
            {
                "label": "Supuesto A",
                "condition": "Si se cumplen las condiciones reglamentarias de ejecución",
                "verdict": f"Corresponde aplicar la regla primaria [{P168}] con interpretación auxiliar [AUX-1].",
                "citations": [P168, "AUX-1"],
            },
            {
                "label": "Supuesto B",
                "condition": "Supuesto B",
                "verdict": NO_REG_ES,
                "citations": [],
            },
        ],
    }
    assert AP.scenarios_view(struct)
    rows = AP.scenarios_view(struct, lang="es")
    assert len(rows) == 2
    assert rows[0]["label"] == "Supuesto A"
    assert rows[0]["condition"] == "Si se cumplen las condiciones reglamentarias de ejecución"
    assert rows[0]["supported"] is True and rows[0]["icon"] == "🔀"
    assert rows[0]["css"] == "scenario-supported"
    assert rows[0]["citations"] == [P168, "AUX-1"]

    # Condicion identica a label se omite para evitar redundancia; rama sin regulacion expresa queda sin citas
    assert rows[1]["label"] == "Supuesto B"
    assert rows[1]["condition"] == ""
    assert rows[1]["supported"] is False and rows[1]["icon"] == "❔"
    assert rows[1]["css"] == "scenario-unsupported"
    assert rows[1]["citations"] == []

    assert AP.scenario_label("title", "en") == "Analysis by scenario"
    assert AP.scenarios_view({}) == []


def test_aux_marks_resolved_by_role_and_stripped_from_visible_text():
    aux_ctx = [
        {
            "passage_id": "EXPLANATORY_GUIDE::P0016",
            "aux_ref": "AUX-1",
            "role": "DOCTRINA_INTERPRETATIVA",
            "doc_id": "EXPLANATORY_GUIDE",
            "authority_level": 2,
            "document_title": "IJF Rules Explanation (Explanatory Guide for Judo Referees)",
            "heading": "Interpretive detail",
            "pages": [16],
            "has_diagram": True,
            "quoted": True,
        },
        {
            "passage_id": "CODE_OF_ETHICS_2023_02_27::P0004",
            "aux_ref": "AUX-2",
            "role": "REGLAMENTO_COMPLEMENTARIO",
            "doc_id": "CODE_OF_ETHICS_2023_02_27",
            "authority_level": 3,
            "document_title": "IJF Code of Ethics",
            "heading": "Scope",
            "pages": [4],
            "has_diagram": False,
            "quoted": True,
        },
    ]
    targets = C.build_targets([{"passage_id": P168, "article_id": "Art. 15", "page_number": 168}])
    aux_targets_es = C.build_auxiliary_targets(aux_ctx, lang="es", root=ROOT)
    assert aux_targets_es["AUX-1"]["label"] == "Doctrina Interpretativa · Pág. 16"
    assert aux_targets_es["AUX-2"]["label"] == "Reglamento Complementario · Pág. 4"

    raw = f"Regla base [{P168}], criterio [AUX-1], ámbito [AUX-2] y marca huérfana [AUX-99]."
    html_es = C.render_rich_text(raw, targets, {}, lang="es", auxiliary=aux_targets_es)
    assert "[AUX-" not in html_es and "AUX-1" not in re.sub(r'title="[^"]*"', "", html_es)
    assert "AUX-99" not in html_es
    assert "ijf-cite-aux" in html_es
    assert "📘 Doctrina Interpretativa · Pág. 16" in html_es
    assert "📘 Reglamento Complementario · Pág. 4" in html_es
    assert "📄 Pág. 168" in html_es

    aux_targets_en = C.build_auxiliary_targets(aux_ctx, lang="en", root=ROOT)
    html_en = C.render_rich_text("Detail [AUX-1].", targets, {}, lang="en", auxiliary=aux_targets_en)
    assert "📘 Interpretive Doctrine · Page 16" in html_en
    assert "[AUX-" not in html_en

    # Con ADA_CITATION_UI=0 tambien se retiran las marcas crudas [AUX-n]
    assert C.strip_aux_marks("Texto con [AUX-1] y [AUX-2].") == "Texto con y." or (
        "[AUX-" not in C.strip_aux_marks("Texto con [AUX-1] y [AUX-2].")
    )


def test_auxiliary_pills_use_role_and_match_aux_ref_in_scenarios():
    aux_ctx = [
        {
            "passage_id": "EXPLANATORY_GUIDE::P0016",
            "aux_ref": "AUX-1",
            "role": "DOCTRINA_INTERPRETATIVA",
            "doc_id": "EXPLANATORY_GUIDE",
            "authority_level": 2,
            "document_title": "Explanatory Guide",
            "heading": "Diagram criteria",
            "pages": [16],
            "has_diagram": True,
            "quoted": True,
        },
        {
            "passage_id": "DISCIPLINARY_CODE_2023_05_04::P0009",
            "aux_ref": "AUX-2",
            "role": "REGLAMENTO_COMPLEMENTARIO",
            "doc_id": "DISCIPLINARY_CODE_2023_05_04",
            "authority_level": 3,
            "document_title": "Disciplinary Code",
            "heading": "Procedure",
            "pages": [9],
            "has_diagram": False,
            "quoted": False,
        },
    ]
    pills = C.build_auxiliary_pills(aux_ctx, lang="es", root=ROOT)
    assert [p["text"] for p in pills] == ["📘 Doctrina Interpretativa · Pág. 16"]
    assert pills[0]["aux_ref"] == "AUX-1"
    assert pills[0]["role"] == "DOCTRINA_INTERPRETATIVA"
    assert "[AUX-1]" in pills[0]["help"]

    # Sin quoted=True, si el texto o escenario menciona AUX-2 se construye su pildora con su role
    unquoted = [dict(aux_ctx[1], quoted=False)]
    pills_from_ref = C.build_auxiliary_pills(unquoted, lang="es", root=ROOT, cited_text="Ver [AUX-2].")
    assert [p["text"] for p in pills_from_ref] == ["📘 Reglamento Complementario · Pág. 9"]


def test_app_wires_scenarios_block_and_auxiliary_context():
    src = _app_src()
    assert "def _render_scenarios_block(" in src
    assert "def _scenario_card_html(" in src
    assert "_ap.scenarios_view(struct, lang)" in src
    assert "_cr.build_auxiliary_targets(" in src
    assert "_cr.strip_aux_marks(" in src
    assert "auxiliary=ctx.get(\"auxiliary\")" in src


def test_scenarios_view_follows_the_v4_status_not_the_wording():
    """V4 (M10c) marca cada escenario: 'status' manda sobre el texto y las citas."""
    struct = {"scenarios": [
        {"label": "A", "verdict": "Texto cualquiera con cita", "citations": [P168], "status": "SIN_REGULACION_EXPRESA"},
        {"label": "B", "verdict": "Otro texto", "citations": ["AUX-1"], "status": "RESPALDADO"},
        {"label": "C", "verdict": "Sin estado y sin citas", "citations": []},
    ]}
    rows = AP.scenarios_view(struct)
    assert [r["supported"] for r in rows] == [False, True, False]
    assert rows[0]["citations"] == [] and rows[1]["citations"] == ["AUX-1"]
    import inspect
    assert "regulación expresa" not in inspect.getsource(AP._is_unsupported_scenario)


def test_role_label_by_level_comes_from_the_manifest_role_table():
    import corpus_manifest as cm
    for level in (1, 2, 3):
        role = cm.level_role(level)["role"]
        assert C.role_display_label(None, level) == C.ROLE_LABELS["es"][role]
    assert C.role_display_label(None, 9) == ""
    import inspect
    assert "_LEVEL_ROLE_FALLBACK" not in inspect.getsource(C)
