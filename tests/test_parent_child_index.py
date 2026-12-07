"""M9a - Ingesta estructural Padre-Hijo, auditoria y capa generada (offline: sin LLM ni red).

Las pruebas unitarias usan paginas sinteticas (sin PDF). Las de la capa real leen data/derived/parent_child_v1.
"""
import json
import os
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
for _p in (os.path.join(ROOT, "src"), os.path.join(ROOT, "scripts")):
    if _p not in sys.path:
        sys.path.insert(0, _p)
import audit_chunks as ac  # noqa: E402
import build_parent_child_index as bpc  # noqa: E402
import domain_lexicon as lex  # noqa: E402

OUT = os.path.join(ROOT, bpc.OUT_REL)


# ------------------------------------------------------------------------------------------------ utilidades

def ln(text, y, size=10.0, bold=False, block="b", x0=50.0):
    return {"text": text, "x0": x0, "y0": y, "x1": x0 + 6 * len(text), "y1": y + size, "size": size,
            "chars": len(text.replace(" ", "")), "bold_chars": len(text.replace(" ", "")) if bold else 0,
            "block": block, "bold": bold}


def page(no, lines, tables=(), images=(), drawings=(), header=True):
    rows = list(lines)
    if header:  # cabecera y numero de pagina en posicion fija: deben quedar fuera de los chunks
        rows = [ln("Test Rules of the Federation", 20, block=f"h{no}"), ln(f"page - {no}", 32, 8, block=f"h{no}")] + rows
        rows.append(ln(str(no), 780, 8, block=f"f{no}", x0=500))
    return {"page": no, "width": 600.0, "height": 800.0, "lines": rows, "tables": list(tables),
            "images": list(images), "drawings": list(drawings)}


def doc(doc_id="TEST_DOC", level=1, mode="headings", aliases=("Test Rules",)):
    return {"doc_id": doc_id, "title": "Test Rules", "authority_level": level, "path": "x.pdf", "sha256": "0" * 64,
            "segmentation": mode, "aliases": list(aliases)}


def ingest(pages, d=None, alias_map=None):
    d = d or doc()
    alias_map = alias_map if alias_map is not None else [(a, d["doc_id"]) for a in d["aliases"]]
    parents, children, coverage, _ = bpc.ingest_document(d, ROOT, bpc.KeywordTagger(), bpc.SanctionTagger(),
                                                         alias_map, pages=pages)
    return parents, children, coverage


def sample_pages():
    return [
        page(1, [ln("Article 17 Osaekomi", 60, 12, True, "a1"),
                 ln("1. The referee announces osaekomi when the hold is established.", 80, block="a2"),
                 ln("2. The contest continues in ne-waza.", 100, block="a3")]),
        page(2, [ln("Article 18 Shido for Lack of Combativity", 60, 12, True, "b1"),
                 ln("1. Negative positions will be penalised by shido.", 80, block="b2"),
                 ln("2. False attacks are defined as:", 100, block="b3"),
                 ln("• Tori has no intention of throwing.", 115, block="b4"),
                 ln("• Tori releases the kumi-kata.", 130, block="b5"),
                 ln("3. Unless in accordance with Article 17, to pull the opponent down is penalised and", 150,
                    block="b6"),
                 ln("the referee shall announce mate.", 165, block="b7")]),
        page(3, [ln("Article 18.1 Penalty Table", 60, 12, True, "c1"),
                 ln("The following table applies:", 80, block="c2"),
                 ln("Shido", 100, block="t1"), ln("Hansoku-make", 100, block="t2", x0=300),
                 ln("Note outside the table.", 140, block="c3"),
                 ln("Minor", 115, block="t3"), ln("Severe", 115, block="t4", x0=300)],
             tables=[(40, 95, 560, 132)]),
        page(4, [ln("Appendix reference: see Appendix C and Article 3 of the Disciplinary Code.", 60, block="d1"),
                 ln("C1.1 Judogi Rules", 90, 12, True, "d2"),
                 ln("The judogi must be white or blue.", 110, block="d3")]),
    ]


# ------------------------------------------------------------------------------------------------ unitarias

def test_boilerplate_headers_and_page_numbers_are_excluded():
    pages = sample_pages()
    parents, children, coverage = ingest(pages)
    blob = "\n".join(c["text"] for c in children)
    assert "Test Rules of the Federation" not in blob and "page - 2" not in blob
    assert all(pg["status"] == "useful" for pg in coverage)
    assert all(pg["child_ids"] for pg in coverage)


def test_headings_open_parents_and_clauses_open_children():
    parents, children, _ = ingest(sample_pages())
    labels = [p["label"] for p in parents]
    assert labels[:4] == ["17", "18", "18.1", "C1.1"] or labels[:3] == ["17", "18", "18.1"]
    art18 = next(p for p in parents if p["label"] == "18")
    kids = [c for c in children if c["parent_id"] == art18["chunk_id"]]
    assert [c["clause_label"] for c in kids] == ["1", "2", "3"]
    assert kids[1]["qualified_label"] == "18-2"
    assert "Tori has no intention" in kids[1]["text"], "la lista queda con su frase introductoria (':')"


def test_parent_is_exact_union_of_children_and_offsets_match():
    parents, children, _ = ingest(sample_pages())
    by_id = {c["chunk_id"]: c for c in children}
    for p in parents:
        kids = [by_id[i] for i in p["child_ids"]]
        assert "\n".join(k["text"] for k in kids) == p["text"]
        for k in kids:
            assert p["text"][k["char_start"]:k["char_end"]] == k["text"]
            assert k["parent_id"] == p["chunk_id"]


def test_children_inherit_hierarchy_path_and_sanction():
    parents, children, _ = ingest(sample_pages())
    art18_1 = next(p for p in parents if p["label"] == "18.1")
    assert art18_1["hierarchy_path"] == ["Test Rules", "Article 18 Shido for Lack of Combativity",
                                         "Article 18.1 Penalty Table"]
    art18 = next(p for p in parents if p["label"] == "18")
    assert art18["sanction"] == {"primary": "shido", "terms": ["shido"], "source": "heading"}
    for c in children:
        parent = next(p for p in parents if p["chunk_id"] == c["parent_id"])
        assert c["hierarchy_path"] == parent["hierarchy_path"]
        assert c["inherited_sanction"] == parent["sanction"]
        assert c["authority_level"] == parent["authority_level"] == 1


def test_sentence_continuation_is_never_split():
    _, children, _ = ingest(sample_pages())
    clause3 = next(c for c in children if c["qualified_label"] == "18-3")
    assert clause3["text"].endswith("the referee shall announce mate.")


def test_table_lines_stay_in_one_child_even_if_reading_order_interleaves():
    parents, children, _ = ingest(sample_pages())
    tables = [c for c in children if c["is_table"]]
    assert len(tables) == 1
    t = tables[0]["text"]
    for cell in ("Shido", "Hansoku-make", "Minor", "Severe"):
        assert cell in t
    assert "Note outside the table." not in t
    assert next(p for p in parents if p["label"] == "18.1")["has_table"] is True


def test_cross_references_structural_and_cross_document():
    d = doc()
    alias_map = [("Disciplinary Code", "DISC"), ("Test Rules", "TEST_DOC")]
    parents, children, _ = ingest(sample_pages(), d, alias_map)
    bpc.resolve_references(parents, children, "TEST_DOC")
    refs = {(r["type"], r["target_label"], r["target_doc_id"]): r for c in children for r in c["cross_references"]}
    art17 = refs[("article", "17", "TEST_DOC")]
    assert art17["resolution"] == "RESUELTA"
    assert art17["resolved_parent_ids"] == [next(p["chunk_id"] for p in parents if p["label"] == "17")]
    assert refs[("appendix", "C", "TEST_DOC")]["resolution"] == "PREFIJO"
    assert refs[("article", "3", "DISC")]["cross_document"] is True
    assert ("document", None, "DISC") in refs


def test_unresolved_reference_in_secondary_document_is_inferred_against_primary():
    primary = bpc.ingest_document(doc(), ROOT, bpc.KeywordTagger(), bpc.SanctionTagger(), [], pages=sample_pages())
    guide_pages = [page(1, [ln("Explanation", 60, 20, True, "g1"),
                            ln("This slide explains Article 18 in detail.", 100, block="g2")], header=False)]
    secondary = bpc.ingest_document(doc("GUIDE", 2, "page", ()), ROOT, bpc.KeywordTagger(), bpc.SanctionTagger(), [],
                                    pages=guide_pages)
    parents, children = primary[0] + secondary[0], primary[1] + secondary[1]
    bpc.resolve_references(parents, children, "TEST_DOC")
    ref = next(r for c in children if c["doc_id"] == "GUIDE" for r in c["cross_references"])
    assert ref["resolution"] == "INFERIDA_PRIMARIA" and ref["inferred_target"] is True
    assert ref["target_doc_id"] == "TEST_DOC" and ref["resolved_parent_ids"]


def test_page_mode_keeps_slide_text_and_diagrams_in_one_parent():
    slides = [
        page(1, [ln("Waza-ari", 60, 28, True, "s1"),
                 ln("• Landing on both elbows is valid.", 120, 16, block="s2"),
                 ln("VALID", 300, 16, block="s3", x0=400), ln("SHIDO", 340, 16, block="s4", x0=400)],
             images=[(380, 200, 560, 400)], header=False),
        page(2, [], images=[(50, 50, 550, 700)], header=False),  # diapositiva solo grafica
        page(3, [ln("Decision 9: grips", 60, 28, True, "s5"), ln("Belt grip is allowed.", 120, 16, block="s6")],
             header=False),
    ]
    parents, children, _ = ingest(slides, doc("GUIDE", 2, "page", ()))
    assert len(parents) == 2
    first = parents[0]
    assert "VALID" in first["text"] and "SHIDO" in first["text"] and "Landing" in first["text"]
    assert first["pages"] == [1, 2] and first["has_diagram"] is True and first["diagram_count"] == 2
    assert parents[1]["label"] == "Decision 9" and parents[1]["has_diagram"] is False
    for c in children:
        assert isinstance(c["has_diagram"], bool) and isinstance(c["diagram_count"], int)


def test_trilingual_keywords_come_from_domain_lexicon():
    tagger = bpc.KeywordTagger()
    kw = tagger.tag("The referee announces osaekomi; a strangulation is shime-waza and the athlete gets a shido.")
    assert {"osaekomi", "shime-waza", "shido"} <= set(kw["jp"])
    assert "inmovilizacion" in kw["es"] and "estrangulacion" in kw["es"]
    assert "referee" in kw["en"] and "arbitro" in kw["es"]
    for entry in lex.JAPANESE_TERMS.values():
        assert set(entry) == {"variants", "en", "es", "en_triggers"}


def test_bm25_ranks_the_matching_child_first():
    _, children, _ = ingest(sample_pages())
    index = bpc.build_bm25(children)
    assert index["doc_ids"] == [c["chunk_id"] for c in children]
    top = bpc.bm25_scores(index, "judogi white blue")[0][0]
    assert "judogi must be white" in next(c for c in children if c["chunk_id"] == top)["text"]
    top_es = bpc.bm25_scores(index, "inmovilizacion")[0][0]  # consulta en espanol: palabras clave del lexico
    assert next(c for c in children if c["chunk_id"] == top_es)["parent_heading"] == "Article 17 Osaekomi"


def test_dense_index_with_fake_embedder(tmp_path):
    faiss = pytest.importorskip("faiss")
    np = pytest.importorskip("numpy")
    _, children, _ = ingest(sample_pages())

    class Fake:
        model_name = "fake"

        def encode(self, texts, batch_size=32, normalize_embeddings=True):
            m = np.array([[len(t) % 7 + 1, t.count("e") + 1, 1.0, 2.0] for t in texts], dtype=np.float32)
            return m / np.linalg.norm(m, axis=1, keepdims=True)

    meta = bpc.build_dense(children, str(tmp_path), Fake())
    assert meta["n"] == len(children) and meta["doc_ids"] == [c["chunk_id"] for c in children]
    assert faiss.read_index(str(tmp_path / "children.faiss")).ntotal == len(children)


# ------------------------------------------------------------------------------------------------ auditoria

def test_audit_detects_orphans_truncation_split_tables_and_bad_inheritance():
    parents, children, _ = ingest(sample_pages())
    rep = ac.Report()
    ac.check_structure(parents, children, rep)
    assert rep.errors == []

    broken = [dict(c) for c in children]
    broken[0] = dict(broken[0], parent_id="NOPE")
    broken[1] = dict(broken[1], text=broken[1]["text"][:-3])
    broken[2] = dict(broken[2], hierarchy_path=["otro"])
    tbl = next(i for i, c in enumerate(broken) if c["is_table"])
    broken[tbl - 1] = dict(broken[tbl - 1], table_ids=broken[tbl]["table_ids"])
    rep = ac.Report()
    ac.check_structure(parents, broken, rep)
    checks = {e["check"] for e in rep.errors}
    assert {"huerfano", "truncado", "herencia", "tabla_partida"} <= checks


def test_audit_detects_mid_sentence_split():
    parents, children, _ = ingest(sample_pages())
    p = next(p for p in parents if len(p["child_ids"]) >= 2)
    kids = [c for c in children if c["parent_id"] == p["chunk_id"]]
    a, b = kids[0], kids[1]
    a_text, b_text = a["text"].rstrip(".:") + " and", "continues " + b["text"]
    a.update(text=a_text, char_end=a["char_start"] + len(a_text))
    shift = len(a_text) + 1
    b.update(text=b_text, char_start=shift, char_end=shift + len(b_text))
    rep = ac.Report()
    ac.check_structure(parents, children, rep)
    assert any(e["check"] == "truncado" and "mitad de frase" in e["detail"] for e in rep.errors)


# ------------------------------------------------------------------------------------------------ capa real

def _real():
    if not os.path.isfile(os.path.join(OUT, "children.jsonl")):
        pytest.skip("capa parent_child_v1 no generada")
    parents = ac._load_jsonl(os.path.join(OUT, "parents.jsonl"))
    children = ac._load_jsonl(os.path.join(OUT, "children.jsonl"))
    return parents, children


def test_real_layer_passes_structural_audit_without_errors():
    _real()
    result = ac.audit(OUT, read_pdfs=False)
    assert result["errors"] == [], result["errors"][:5]
    assert set(result["documents"]) == {d["doc_id"] for d in ac.cm.load_manifest()["documents"]}
    for did, m in result["documents"].items():
        assert m["useful_page_coverage_pct"] == 100.0, did
        assert m["orphans"] == 0 and m["truncated"] == 0, did
        assert m["illustrated_pages_indexed"] == m["illustrated_pages"], did


def test_real_layer_article_18_1_1_structure():
    parents, children = _real()
    p = next(p for p in parents if p["doc_id"] == "SOR_2026_08_14" and p["label"] == "18.1.1")
    assert p["page_start"] == 177 and p["authority_level"] == 1
    assert p["sanction"]["primary"] == "shido" and p["sanction"]["source"] == "heading"
    kids = [c for c in children if c["parent_id"] == p["chunk_id"]]
    labels = [c["qualified_label"] for c in kids]
    assert [lab for lab in labels if lab] [:5] == ["18.1.1-1", "18.1.1-2", "18.1.1-3", "18.1.1-4", "18.1.1-5"]
    clause3 = kids[labels.index("18.1.1-3")]
    ref = next(r for r in clause3["cross_references"] if r["target_label"] == "10")
    target = next(x for x in parents if x["chunk_id"] == ref["resolved_parent_ids"][0])
    assert target["label"] == "10" and ref["resolution"] == "RESUELTA"
    assert "ne-waza" in clause3["search_keywords"]["jp"]


def test_real_layer_guide_is_page_cased_with_diagram_metadata():
    parents, children = _real()
    guide = [p for p in parents if p["doc_id"] == "EXPLANATORY_GUIDE"]
    assert guide and all(p["authority_level"] == 2 for p in guide)
    assert all(len(p["pages"]) >= 1 for p in guide)
    assert sum(p["has_diagram"] for p in guide) >= 50
    for c in children:
        assert isinstance(c["has_diagram"], bool) and c["diagram_count"] >= 0


def test_real_layer_indices_are_aligned():
    parents, children = _real()
    idx = json.load(open(os.path.join(OUT, "indices.json"), encoding="utf-8"))
    assert idx["child_to_parent"] == {c["chunk_id"]: c["parent_id"] for c in children}
    bm25 = json.load(open(os.path.join(OUT, "bm25_index.json"), encoding="utf-8"))
    assert bm25["doc_ids"] == [c["chunk_id"] for c in children]
    top = bpc.bm25_scores(bm25, "intentionally go outside the contest area shido")[0][0]
    assert next(c for c in children if c["chunk_id"] == top)["qualified_label"] == "18.1.1-5"
