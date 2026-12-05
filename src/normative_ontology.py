"""
Normative Ontology Module for IJF SOR Assistant (RRE 3.0 Architecture).
Provides structured domain taxonomy across 15 official IJF families,
cross-lingual lemma mapping (Spanish -> English), and dynamic procedural term dampening.
"""

from typing import Dict, List, Set, Tuple
import re

from src.domain_lexicon import ONTOLOGY_CANONICAL_LEMMAS_EN, ONTOLOGY_SPANISH_TRIGGERS

class NormativeDomain:
    ETHICS_AND_CONDUCT = "ETHICS_AND_CONDUCT"
    SCORES = "SCORES"
    HOLDINGS_NEWAZA = "HOLDINGS_NEWAZA"
    CHOKES_JOINTLOCKS = "CHOKES_JOINTLOCKS"
    HEAD_AND_SPINE = "HEAD_AND_SPINE"
    SHIDO_PENALTIES = "SHIDO_PENALTIES"
    HANSOKU_MAKE = "HANSOKU_MAKE"
    CADET_RESTRICTIONS = "CADET_RESTRICTIONS"
    WEIGH_IN = "WEIGH_IN"
    JUDOGI_EQUIPMENT = "JUDOGI_EQUIPMENT"
    TATAMI_CONTEST_AREA = "TATAMI_CONTEST_AREA"
    REFEREE_PROTOCOL = "REFEREE_PROTOCOL"
    MEDICAL_AND_INJURY = "MEDICAL_AND_INJURY"
    DRAW_AND_CONTEST_SYSTEM = "DRAW_AND_CONTEST_SYSTEM"
    OFFICIALS_AND_COMMISSIONS = "OFFICIALS_AND_COMMISSIONS"


class NormativeOntology:
    """
    Structured domain knowledge catalog for the International Judo Federation (IJF)
    Sport and Organisation Rules (SOR 2026-08).
    Maps multi-lingual query concepts into canonical normative lemmas and priority articles.
    """

    # 1. Official Canonical Lemmas by Family
    FAMILY_LEMMAS: Dict[str, Dict[str, any]] = {
        NormativeDomain.ETHICS_AND_CONDUCT: {
            "canonical_lemmas_en": ONTOLOGY_CANONICAL_LEMMAS_EN[NormativeDomain.ETHICS_AND_CONDUCT],
            "spanish_triggers": ONTOLOGY_SPANISH_TRIGGERS[NormativeDomain.ETHICS_AND_CONDUCT],
            "priority_articles": ["Article 18.2.2", "D1.1", "1.1.1", "1.2.1", "G1.3"]
        },

        NormativeDomain.HEAD_AND_SPINE: {
            "canonical_lemmas_en": ONTOLOGY_CANONICAL_LEMMAS_EN[NormativeDomain.HEAD_AND_SPINE],
            "spanish_triggers": ONTOLOGY_SPANISH_TRIGGERS[NormativeDomain.HEAD_AND_SPINE],
            "priority_articles": ["Article 18.2.1", "Article 14", "Article 18.1.4"]
        },

        NormativeDomain.CADET_RESTRICTIONS: {
            "canonical_lemmas_en": ONTOLOGY_CANONICAL_LEMMAS_EN[NormativeDomain.CADET_RESTRICTIONS],
            "spanish_triggers": ONTOLOGY_SPANISH_TRIGGERS[NormativeDomain.CADET_RESTRICTIONS],
            "priority_articles": ["Article 18.1.4"]
        },

        NormativeDomain.SCORES: {
            "canonical_lemmas_en": ONTOLOGY_CANONICAL_LEMMAS_EN[NormativeDomain.SCORES],
            "spanish_triggers": ONTOLOGY_SPANISH_TRIGGERS[NormativeDomain.SCORES],
            "priority_articles": ["Article 14", "Article 15"]
        },

        NormativeDomain.HOLDINGS_NEWAZA: {
            "canonical_lemmas_en": ONTOLOGY_CANONICAL_LEMMAS_EN[NormativeDomain.HOLDINGS_NEWAZA],
            "spanish_triggers": ONTOLOGY_SPANISH_TRIGGERS[NormativeDomain.HOLDINGS_NEWAZA],
            "priority_articles": ["Article 16", "Article 11"]
        },

        NormativeDomain.CHOKES_JOINTLOCKS: {
            "canonical_lemmas_en": ONTOLOGY_CANONICAL_LEMMAS_EN[NormativeDomain.CHOKES_JOINTLOCKS],
            "spanish_triggers": ONTOLOGY_SPANISH_TRIGGERS[NormativeDomain.CHOKES_JOINTLOCKS],
            "priority_articles": ["Article 17", "Article 18.2.2"]
        },

        NormativeDomain.SHIDO_PENALTIES: {
            "canonical_lemmas_en": ONTOLOGY_CANONICAL_LEMMAS_EN[NormativeDomain.SHIDO_PENALTIES],
            "spanish_triggers": ONTOLOGY_SPANISH_TRIGGERS[NormativeDomain.SHIDO_PENALTIES],
            "priority_articles": ["Article 18.1", "Article 18.1.1", "Article 18.1.2", "Article 18.1.3"]
        },

        NormativeDomain.HANSOKU_MAKE: {
            "canonical_lemmas_en": ONTOLOGY_CANONICAL_LEMMAS_EN[NormativeDomain.HANSOKU_MAKE],
            "spanish_triggers": ONTOLOGY_SPANISH_TRIGGERS[NormativeDomain.HANSOKU_MAKE],
            "priority_articles": ["Article 18.2", "Article 18.2.1", "Article 18.2.2", "Article 18.3"]
        },

        NormativeDomain.WEIGH_IN: {
            "canonical_lemmas_en": ONTOLOGY_CANONICAL_LEMMAS_EN[NormativeDomain.WEIGH_IN],
            "spanish_triggers": ONTOLOGY_SPANISH_TRIGGERS[NormativeDomain.WEIGH_IN],
            "priority_articles": ["6.2", "6.3", "Article 1.7"]
        },

        NormativeDomain.JUDOGI_EQUIPMENT: {
            "canonical_lemmas_en": ONTOLOGY_CANONICAL_LEMMAS_EN[NormativeDomain.JUDOGI_EQUIPMENT],
            "spanish_triggers": ONTOLOGY_SPANISH_TRIGGERS[NormativeDomain.JUDOGI_EQUIPMENT],
            "priority_articles": ["C1.1", "C1.9", "Article 3"]
        },

        NormativeDomain.TATAMI_CONTEST_AREA: {
            "canonical_lemmas_en": ONTOLOGY_CANONICAL_LEMMAS_EN[NormativeDomain.TATAMI_CONTEST_AREA],
            "spanish_triggers": ONTOLOGY_SPANISH_TRIGGERS[NormativeDomain.TATAMI_CONTEST_AREA],
            "priority_articles": ["8.5", "8.6", "8.7", "8.8", "8.9"]
        },

        NormativeDomain.REFEREE_PROTOCOL: {
            "canonical_lemmas_en": ONTOLOGY_CANONICAL_LEMMAS_EN[NormativeDomain.REFEREE_PROTOCOL],
            "spanish_triggers": ONTOLOGY_SPANISH_TRIGGERS[NormativeDomain.REFEREE_PROTOCOL],
            "priority_articles": ["Article 2", "Article 3", "Article 4", "7.1"]
        },

        NormativeDomain.MEDICAL_AND_INJURY: {
            "canonical_lemmas_en": ONTOLOGY_CANONICAL_LEMMAS_EN[NormativeDomain.MEDICAL_AND_INJURY],
            "spanish_triggers": ONTOLOGY_SPANISH_TRIGGERS[NormativeDomain.MEDICAL_AND_INJURY],
            "priority_articles": ["Article 20", "Article 20.1", "Article 20.2", "Article 20.3", "Article 20.3.1", "Article 20.3.2", "E1.5"]
        },

        NormativeDomain.DRAW_AND_CONTEST_SYSTEM: {
            "canonical_lemmas_en": ONTOLOGY_CANONICAL_LEMMAS_EN[NormativeDomain.DRAW_AND_CONTEST_SYSTEM],
            "spanish_triggers": ONTOLOGY_SPANISH_TRIGGERS[NormativeDomain.DRAW_AND_CONTEST_SYSTEM],
            "priority_articles": ["2.5", "2.7", "3.3"]
        },

        NormativeDomain.OFFICIALS_AND_COMMISSIONS: {
            "canonical_lemmas_en": ONTOLOGY_CANONICAL_LEMMAS_EN[NormativeDomain.OFFICIALS_AND_COMMISSIONS],
            "spanish_triggers": ONTOLOGY_SPANISH_TRIGGERS[NormativeDomain.OFFICIALS_AND_COMMISSIONS],
            "priority_articles": ["1.2.1", "1.2.2", "Article 21"]
        }
    }

    # Procedural generic words that frequently dominate BM25 ranking when specific verbs are present
    PROCEDURAL_DAMPEN_WORDS: Set[str] = {
        "athlete", "athletes", "competitor", "competitors", "competition", "competitions",
        "team", "teams", "event", "events", "rule", "rules", "system", "systems", "category", "categories"
    }

    @classmethod
    def expand_token_stream(cls, tokens: List[str]) -> Tuple[List[str], Set[str]]:
        """
        Expands raw token stream using normative family definitions.
        Returns:
            - augmented_tokens: original tokens + canonical domain lemmas in English
            - detected_domains: set of domain identifiers triggered by the query
        """
        augmented = list(tokens)
        detected_domains: Set[str] = set()
        existing_tokens = set(tokens)

        # Check each token against spanish triggers across all domains
        for t in tokens:
            t_clean = t.lower()
            for domain_name, data in cls.FAMILY_LEMMAS.items():
                triggers = data["spanish_triggers"]
                if t_clean in triggers:
                    detected_domains.add(domain_name)
                    syn_phrase = triggers[t_clean]
                    for w in syn_phrase.split():
                        if w not in existing_tokens:
                            augmented.append(w)
                            existing_tokens.add(w)

        # If domain detected, enrich with domain canonical lemmas to anchor dense and sparse channels
        for dom in detected_domains:
            lemmas = cls.FAMILY_LEMMAS[dom]["canonical_lemmas_en"]
            for lemma in lemmas:
                for w in lemma.split():
                    if w not in existing_tokens:
                        augmented.append(w)
                        existing_tokens.add(w)

        return augmented, detected_domains

    @classmethod
    def get_priority_articles(cls, detected_domains: Set[str]) -> List[str]:
        """Returns priority articles associated with the detected normative domains."""
        articles = []
        for dom in detected_domains:
            articles.extend(cls.FAMILY_LEMMAS.get(dom, {}).get("priority_articles", []))
        return list(dict.fromkeys(articles))


# ---------------------------------------------------------------------------------------------------------------
# F5: anclas estructurales de las senales de tema del RRE. Cada ancla describe un pasaje por su ARTICULO (o familia
# de apendice) y por CONCEPTOS de su texto, nunca por identificador de pasaje ni por numero de pagina. Asi una regla
# de tema sigue apuntando al articulo correcto aunque el corpus se re-segmente o cambie la paginacion.
#   articles: article_id exactos; families: prefijo de apendice ("E1" -> E1.2, E1.3...);
#   any / all / none: conceptos (minusculas) que el texto del pasaje debe contener.
# ---------------------------------------------------------------------------------------------------------------
GESTURE_ARTICLES: Tuple[str, ...] = ("Article 4",)

TOPIC_ANCHORS: Dict[str, Dict[str, Tuple[str, ...]]] = {
    "osaekomi_safety_area": {"articles": ("Article 17",), "all": ("safety area",)},
    "newaza_outside_safety_area": {"all": ("ne-waza", "go out of the safety area")},
    "newaza_outside_contest_area": {"articles": ("Article 5",), "all": ("outside the contest area",)},
    "lateral_landing_score": {"articles": ("Article 15",), "all": ("side", "degree")},
    "uke_bridge": {"articles": ("Article 14",), "any": ("bridge", "voluntarily makes a", "cervical")},
    "head_diving": {"articles": ("Article 18.2.1", "Article 18.2.2"), "any": ("head diving",)},
    "cadet_reverse_seoi": {"articles": ("Article 18.1.4",), "any": ("reverse seoi",)},
    "cadet_head": {"articles": ("Article 18.1.4",), "none": ("reverse seoi",)},
    "spirit_of_judo": {"articles": ("Article 18.2.2",), "any": ("spirit of judo",)},
    "concussion_medical": {"families": ("E1",), "any": ("concussion",)},
    "grip_pistol_pocket_cross": {"articles": ("Article 18.1.2",), "any": ("pistol", "pocket", "cross grip", "bending")},
    "grip_under_belt": {"articles": ("Article 18.1.2",), "any": ("under the belt",)},
    "grip_leg_trousers": {"articles": ("Article 18.1.2",), "any": ("trouser",)},
    "grip_break_inside_interlock": {"articles": ("Article 18.1.2",), "any": ("inside the sleeve", "interlock")},
}

# Familias de apendice (prefijo del article_id): reglamento del judogi, glosario/terminologia e historial de versiones.
JUDOGI_APPENDIX = "C1"
GLOSSARY_APPENDIX = "G1"
HISTORY_APPENDIX = "H1"


def article_family(article_id) -> str:
    """'C1.10' -> 'C1'; 'E1.2' -> 'E1'; 'Article 18.1.2' -> 'Article 18'."""
    return str(article_id or "").strip().split(".")[0]


def is_gesture_passage(passage: dict) -> bool:
    """Pasaje del articulo de gestos arbitrales (por article_id o por encabezado, no por pagina)."""
    if str(passage.get("article_id") or "").strip() in GESTURE_ARTICLES:
        return True
    return "gestures" in " ".join(passage.get("heading_path") or []).lower()


def matches_anchor(passage: dict, anchor: str) -> bool:
    spec = TOPIC_ANCHORS[anchor]
    art = str(passage.get("article_id") or "").strip()
    if spec.get("articles") and art not in spec["articles"]:
        return False
    if spec.get("families") and article_family(art) not in spec["families"]:
        return False
    text = str(passage.get("text_original") or "").lower()
    if spec.get("any") and not any(t in text for t in spec["any"]):
        return False
    if spec.get("all") and not all(t in text for t in spec["all"]):
        return False
    return not any(t in text for t in spec.get("none", ()))
