"""article_units_v2: reproducible, literal, sin ruido, H1 fuera del conjunto normativo y ventanas trazables."""
import copy
import json
import os
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPTS = os.path.join(ROOT, "scripts")
if SCRIPTS not in sys.path:
    sys.path.insert(0, SCRIPTS)

pytest.importorskip("tokenizers")

import build_clean_units as bcu  # noqa: E402

OUT_DIR = os.path.join(ROOT, bcu.OUT_REL)


@pytest.fixture(scope="module")
def tokenizer():
    try:
        return bcu.load_tokenizer()
    except FileNotFoundError as exc:
        pytest.skip(str(exc))


@pytest.fixture(scope="module")
def inputs():
    return bcu.load_inputs()


@pytest.fixture(scope="module")
def built(inputs, tokenizer):
    files, units, windows, stats, report = bcu.build_artifacts(inputs, *tokenizer)
    return {"files": files, "units": units, "windows": windows, "stats": stats, "report": report}


def test_artifacts_on_disk_are_reproducible(built):
    assert bcu.check_against_disk(built["files"], OUT_DIR) == []


def test_validation_is_clean(built):
    report = built["report"]
    assert report["accepted"], report["failures"][:5]
    checks = report["checks"]
    assert checks["page_headers_in_v2"] == 0
    assert checks["orphan_continuations"] == 0
    assert checks["v1_level1_partitioned"] == checks["v1_level1_units"]
    assert checks["search_windows_verified_literal"] == len(built["windows"])


def test_unit_text_is_the_literal_union_of_page_slices(built, inputs):
    pages = bcu.page_texts(inputs["passages"])
    for u in built["units"]:
        parts = [pages[s["page"]][s["char_start"]:s["char_end"]] for s in u["segments"]]
        rebuilt = parts[0]
        for part in parts[1:]:
            rebuilt += ("" if rebuilt.endswith("\n") else "\n") + part
        assert rebuilt == u["text"], u["unit_id"]
        assert u["original_passage_ids"] and all(bcu.SOR_ID_RE.match(p) for p in u["original_passage_ids"])


def test_version_history_is_kept_out_of_the_normative_set(built):
    non_normative = [u for u in built["units"] if not u["is_normative"]]
    assert [u["article_label"] for u in non_normative] == ["H1.1"]
    h1 = non_normative[0]
    assert h1["non_normative_reason"] and h1["original_passage_ids"]
    assert not (h1["search_window_ids"] or h1["cross_refs"] or h1["exception_markers"] or h1["prohibition_markers"])
    assert all(w["unit_id"] != h1["unit_id"] for w in built["windows"])


def test_long_normative_units_have_literal_overlapping_windows(built):
    units = {u["unit_id"]: u for u in built["units"]}
    for u in units.values():
        assert bool(u["search_window_ids"]) == (u["is_normative"] and u["token_count"] > bcu.WINDOW_THRESHOLD), \
            u["unit_id"]
    by_unit = {}
    for w in built["windows"]:
        parent = units[w["unit_id"]]
        assert parent["text"][w["char_start"]:w["char_end"]] == w["text"], w["window_id"]
        assert 0 < w["token_end"] - w["token_start"] <= bcu.WINDOW_TOKENS
        assert w["original_passage_ids"] and set(w["original_passage_ids"]) <= set(parent["original_passage_ids"])
        by_unit.setdefault(w["unit_id"], []).append(w)
    for uid, ws in by_unit.items():
        assert ws[0]["token_start"] == 0 and ws[-1]["token_end"] == units[uid]["token_count"]
        for a, b in zip(ws, ws[1:]):
            assert b["token_start"] < a["token_end"], (a["window_id"], b["window_id"])


def test_every_window_fits_the_dense_model(built, tokenizer):
    tok = tokenizer[0]
    lengths = [len(e.ids) for e in tok.encode_batch([w["text"] for w in built["windows"]])]
    assert max(lengths) <= bcu.DENSE_TOKEN_WINDOW


def test_relations_are_literal_and_resolve_to_v2_units(built):
    ids = {u["unit_id"] for u in built["units"]}
    for u in built["units"]:
        for r in u["cross_refs"]:
            assert " ".join(u["text"][r["char_start"]:r["char_end"]].split()) == r["raw"]
            assert set(r["target_unit_ids"]) <= ids
            assert not (r["char_start"] < bcu.heading_end(u) and r["target"] == u["article_label"])
        for mk in u["exception_markers"]:
            assert bcu.EXCEPTION_RE.fullmatch(u["text"], mk["char_start"], mk["char_end"])
        for mk in u["prohibition_markers"]:
            assert dict(bcu.PROHIBITION_RES)[mk["kind"]].fullmatch(u["text"], mk["char_start"], mk["char_end"])
    relations = built["stats"]["relations"]
    assert relations["cross_refs"]["v1_lost"] == 0
    assert relations["exception_markers"]["v1_lost"] == 0


@pytest.mark.parametrize("mutation, code", [
    ("text", "LITERALIDAD"),
    ("passage", "MAPEO_PASAJES"),
    ("window", "VENTANA_NO_LITERAL"),
])
def test_validation_detects_corruption(built, inputs, mutation, code):
    units, windows = copy.deepcopy(built["units"]), copy.deepcopy(built["windows"])
    if mutation == "text":
        units[5]["text"] = units[5]["text"][:-1] + "#"
    elif mutation == "passage":
        units[5]["original_passage_ids"] = units[5]["original_passage_ids"][:-1] + ["SOR-2026-08-P999-S999"]
    else:
        windows[0]["text"] = windows[0]["text"][1:]
    report = bcu.validate(units, windows, [], [], inputs["v1_units"], inputs["passages"])
    assert not report["accepted"]
    assert code in {f["code"] for f in report["failures"]}


def test_disk_metadata_records_inputs(inputs):
    with open(os.path.join(OUT_DIR, "metadata.json"), encoding="utf-8") as f:
        meta = json.load(f)
    import hashlib
    assert meta["input_corpus_file_sha256"] == hashlib.sha256(inputs["raw"]["corpus"]).hexdigest()
    assert meta["input_v1_units_file_sha256"] == hashlib.sha256(inputs["raw"]["v1_units"]).hexdigest()
    assert meta["normative_status"] == "DERIVADA_NO_NORMATIVA"
