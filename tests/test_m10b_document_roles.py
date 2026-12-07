"""M10b - Gobierno de roles documentales: tabla unica de roles en el manifiesto y su aplicacion al catalogo
(offline: sin LLM ni red)."""
import copy
import os
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "src"))
import corpus_manifest as cm  # noqa: E402
from document_governance import (  # noqa: E402
    DocumentAuthority, EligibilityStatus, EvidenceItem, EvidenceRole, ValidityStatus,
)
from document_validator import DocumentValidator  # noqa: E402

MIRRORS = {"KUN-DIS-001": "DISCIPLINARY_CODE_2023_05_04", "KUN-ETH-001": "CODE_OF_ETHICS_2023_02_27",
           "KUN-QSY-001": "LA28_QUALIFICATION_SYSTEM_2026_05_12"}


@pytest.fixture(scope="module")
def manifest():
    return cm.load_manifest()


@pytest.fixture(scope="module")
def validator():
    return DocumentValidator()


def _item(evidence_id, document_id, role, authority, text="Waza-ari is awarded for a throw with control."):
    return EvidenceItem(evidence_id=evidence_id, document_id=document_id, content_text=text, role=role,
                        authority=authority, validity=ValidityStatus.VIGENTE,
                        eligibility=EligibilityStatus.ELIGIBLE_INTERPRETATIVA, semantic_relevance_score=0.9)


# --------------------------------------------------------------------------- tabla unica (corpus_manifest)
def test_role_table_is_the_single_source_of_roles(manifest):
    table = cm.role_table(manifest)
    assert sorted(table) == [1, 2, 3]
    assert table[1]["role"] == "NORMA_PRIMARIA" and table[1]["decisive"] is True
    assert table[2]["role"] == "DOCTRINA_INTERPRETATIVA" and table[2]["decisive"] is False
    assert table[3]["role"] == "REGLAMENTO_COMPLEMENTARIO" and table[3]["decisive"] is False
    for level, entry in table.items():
        assert DocumentAuthority[entry["catalog_authority"]]
        assert EvidenceRole[entry["evidence_role"]]
        assert entry["citable"] is (level == 1)


def test_every_document_role_matches_its_level(manifest):
    table = cm.role_table(manifest)
    for doc in manifest["documents"]:
        assert doc["role"] == table[doc["authority_level"]]["role"]
        assert cm.level_role(doc["authority_level"], manifest)["role"] == doc["role"]
    assert cm.level_role(7, manifest) is None and cm.level_role("x", manifest) is None


def test_catalog_links_map_official_rows_and_mirrors(manifest):
    links = cm.catalog_links(manifest)
    official = {cid for cid, link in links.items() if link["link"] == "OFFICIAL"}
    assert {"DOC-SOR-2026-08", "DOC-EXG-2023", "DOC-DIS-2023", "DOC-ETH-2023", "DOC-QSY-2026"} <= official
    for cid, doc_id in MIRRORS.items():
        assert links[cid]["link"] == "MIRROR" and links[cid]["doc_id"] == doc_id
        assert links[cid]["role"] == "REGLAMENTO_COMPLEMENTARIO"
    assert links["DOC-SOR-2026-08"]["catalog_authority"] == "TIER_1_NORMATIVE_PRIMARY"


def test_schema_1_0_manifest_stays_valid_without_role_table(manifest):
    legacy = {"schema_version": "1.0", "documents": copy.deepcopy(manifest["documents"])}
    for doc in legacy["documents"]:
        for key in ("role", "catalog_id", "mirror_catalog_ids"):
            doc.pop(key, None)
    assert cm.validate_manifest(legacy) == []
    assert cm.role_table(legacy) == {} and cm.catalog_links(legacy) == {}


@pytest.mark.parametrize("mutate, expected", [
    (lambda m: m.pop("authority_levels"), "tabla de roles"),
    (lambda m: m["authority_levels"]["2"].update(decisive=True), "solo el nivel 1"),
    (lambda m: m["authority_levels"]["3"].pop("evidence_role"), "falta evidence_role"),
    (lambda m: m["authority_levels"]["1"].update(citable="si"), "booleano"),
    (lambda m: m["authority_levels"]["3"].update(role="DOCTRINA_INTERPRETATIVA"), "rol distinto"),
    (lambda m: m["documents"][1].update(role="NORMA_PRIMARIA"), "no corresponde al nivel"),
    (lambda m: m["documents"][2].update(mirror_catalog_ids=["KUN-DIS-001"]), "enlazado a"),
    (lambda m: m["documents"][2].update(catalog_id="DOC-SOR-2026-08"), "enlazado a"),
])
def test_schema_1_1_validation_rejects_inconsistent_roles(manifest, mutate, expected):
    broken = copy.deepcopy(manifest)
    mutate(broken)
    errors = cm.validate_manifest(broken)
    assert any(expected in e for e in errors), errors


# --------------------------------------------------------------------------- aplicacion (document_validator)
def test_validator_retires_mirror_copies(validator):
    assert set(validator.superseded_mirrors) == set(MIRRORS)
    assert set(validator.governance_report["mirrors_superseded"]) == set(MIRRORS)
    for cid in MIRRORS:
        assert validator.get_document(cid) is not None  # sigue en el catalogo (SHADOW intacto)
        assert validator.validate_document_eligibility(cid) == EligibilityStatus.NO_ELEGIBLE
    assert validator.validate_document_eligibility("DOC-DIS-2023") == EligibilityStatus.ELIGIBLE_INTERPRETATIVA


def test_validator_aligns_catalog_authority_with_role_table(validator, manifest):
    for cid, link in cm.catalog_links(manifest).items():
        if link["link"] == "OFFICIAL" and validator.get_document(cid):
            assert validator.get_document(cid).authority.name == link["catalog_authority"]


def test_validator_normalizes_a_divergent_catalog_authority(manifest):
    divergent = copy.deepcopy(manifest)
    guide = next(d for d in divergent["documents"] if d["authority_level"] == 2)
    guide["authority_level"], guide["role"] = 3, "REGLAMENTO_COMPLEMENTARIO"
    v = DocumentValidator(manifest=divergent)
    assert v.get_document(guide["catalog_id"]).authority == DocumentAuthority.TIER_2_OFFICIAL_AMENDMENT
    assert any(guide["catalog_id"] in n for n in v.governance_report["normalized"])


def test_validator_reports_unlinked_documents(validator):
    warnings = " | ".join(validator.governance_report["warnings"])
    assert "LA28_QUALIFICATION_FAQ_2026_06_12: sin catalog_id" in warnings


def test_role_for_resolves_catalog_and_manifest_ids(validator):
    assert validator.role_for("DOC-EXG-2023")["role"] == "DOCTRINA_INTERPRETATIVA"
    assert validator.role_for("EXPLANATORY_GUIDE")["role"] == "DOCTRINA_INTERPRETATIVA"
    assert validator.role_for("KUN-ETH-001")["link"] == "MIRROR"
    assert validator.role_for("SOR_2026_08_14")["role"] == "NORMA_PRIMARIA"
    assert validator.role_for("PPT-002") is None


def test_invalid_manifest_is_fail_soft():
    v = DocumentValidator(manifest={"schema_version": "1.1", "documents": []})
    assert v.superseded_mirrors == {} and v.catalog
    assert any("manifiesto no aplicado" in w for w in v.governance_report["warnings"])
    assert v.validate_document_eligibility("KUN-DIS-001") == EligibilityStatus.ELIGIBLE_INTERPRETATIVA


def test_certified_bundle_drops_mirror_evidence_and_keeps_official(validator):
    items = [
        _item("SOR-1", "DOC-SOR-2026-08", EvidenceRole.NORMA_PRIMARIA, DocumentAuthority.TIER_1_NORMATIVE_PRIMARY),
        _item("KUN-DIS-001-C1", "KUN-DIS-001", EvidenceRole.COMPLEMENTO_INTERPRETATIVO,
              DocumentAuthority.TIER_2_OFFICIAL_AMENDMENT),
        _item("DIS-1", "DOC-DIS-2023", EvidenceRole.COMPLEMENTO_INTERPRETATIVO,
              DocumentAuthority.TIER_2_OFFICIAL_AMENDMENT),
    ]
    bundle = validator.build_certified_bundle("BND-M10B", "waza-ari throw with control", items)
    assert [i.evidence_id for i in bundle.primary_normative_evidence] == ["SOR-1"]
    assert [i.evidence_id for i in bundle.interpretive_evidence] == ["DIS-1"]
    assert items[1].eligibility == EligibilityStatus.NO_ELEGIBLE
