"""M14a/b/c: vocabulario centralizado en domain_lexicon y catalogos fijos en config/*.json."""
import json
import os
import re

from src import domain_lexicon as lex
from src.normative_semantic_ranker import NormativeSemanticRanker
from src.normative_validator import NormativeValidator
from src.ood_detector import OODDetector
from src.referee_command_disambiguator import RefereeCommandDisambiguator
from src.response_structurer import apply_term_rewrites
from src.rre_engine import FIGURE_SECTION_MAP, ReasoningRetrievalEngine as RREEngine

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _src(name):
    with open(os.path.join(ROOT, "src", name), encoding="utf-8") as fh:
        return fh.read()


# M14a
def test_clause_canonical_comes_from_lexicon():
    assert RREEngine._CLAUSE_TOKEN_CANONICAL is lex.CLAUSE_TOKEN_CANONICAL
    assert RREEngine._normalize_clause_token("pinned") == "osaekomi"
    assert RREEngine._normalize_clause_token("mate") == "mate"


def test_term_rewrites_per_field():
    assert apply_term_rewrites("Ippon!  sore-made!", "summary") == "Ippon! Sore-Made!"
    assert apply_term_rewrites("el tercer Shido", "analysis") == "el tercer (3er) Shido"
    assert apply_term_rewrites("el tercer Shido", "summary") == "el tercer Shido"
    both = "tercer (3er) Shido y tercer Shido"
    assert apply_term_rewrites(both, "analysis") == both


def test_no_hardcoded_terms_left_in_consumers():
    assert "Sore-made!" not in _src("response_structurer.py")
    assert '"pinned": "osaekomi"' not in _src("rre_engine.py")


# M14b
def test_vocabularies_are_lexicon_objects():
    assert OODDetector.HIGH_WEIGHT_TERMS is lex.OOD_HIGH_WEIGHT_TERMS
    assert "koka" in OODDetector.UNREGULATED_ASPECT_WORDS and "koka" not in OODDetector.HIGH_WEIGHT_TERMS
    assert NormativeSemanticRanker.EVALUATION_TRIGGERS is lex.RANKER_EVALUATION_TRIGGERS
    assert RefereeCommandDisambiguator.MATERIAL_EQUIPMENT_TRIGGERS is lex.COMMAND_MATERIAL_EQUIPMENT_TRIGGERS
    for name in ("ood_detector.py", "normative_semantic_ranker.py", "referee_command_disambiguator.py"):
        assert not re.search(r"Set\[str\] = \{", _src(name)), name


# M14c
def test_figure_map_loaded_from_config():
    with open(os.path.join(ROOT, "config", "figure_section_map.json"), encoding="utf-8") as fh:
        data = json.load(fh)
    assert set(FIGURE_SECTION_MAP) == set(data["figures"])
    assert FIGURE_SECTION_MAP["f1.3.6"] == ["SOR-2026-08-P038-S042"]
    assert "f1_to_sec2" not in _src("rre_engine.py")


def test_penalty_catalog_loaded_from_config():
    with open(os.path.join(ROOT, "config", "penalty_catalog.json"), encoding="utf-8") as fh:
        data = json.load(fh)
    assert NormativeValidator.CANONICAL_PENALTY_MAP == data["codes"]
    assert NormativeValidator.CANONICAL_PENALTY_MAP["PS34"]["scope"] == "cadet"
    assert '"PS1": {' not in _src("normative_validator.py")
