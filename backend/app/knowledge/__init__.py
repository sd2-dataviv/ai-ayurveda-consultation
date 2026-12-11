"""Versioned clinic knowledge: intake questionnaire, catalogue seed and rules."""
import json
import re
from functools import lru_cache
from pathlib import Path

_DIR = Path(__file__).parent

@lru_cache(maxsize=1024)
def keyword_re(word: str) -> re.Pattern:
    """A knowledge-file keyword as a pattern. It matches at the start of a word, so "constipat" finds "constipation"
    and "gas" finds "gassy" but not "Vegas"; a leading "=" asks for the whole word only, so "=heart" finds "heart
    disease" but not "heartburn", and "=til" (sesame) finds "til oil" but not "till now"."""
    if word.startswith("="):
        return re.compile(r"\b" + re.escape(word[1:].lower()) + r"\b")
    return re.compile(r"\b" + re.escape(word.lower()))


def mentions(text: str, words) -> bool:
    """True if any keyword (see keyword_re) occurs in the text."""
    t = (text or "").lower()
    return any(keyword_re(w).search(t) for w in words)


DOSHAS = ("vata", "pitta", "kapha")
# Catalogue item kinds. Advice is followed at home (no sessions); therapies and consultations have sessions and may need
# a therapy room; formulations are herbal medicines and only a doctor can add them to a plan.
ADVICE_KINDS = frozenset({"diet", "lifestyle", "yoga"})
SESSION_KINDS = frozenset({"therapy", "doctor_consult"})
KINDS = ADVICE_KINDS | SESSION_KINDS | {"formulation"}
KIND_LABELS = {"diet": "Diet", "lifestyle": "Lifestyle", "yoga": "Yoga & breathing", "therapy": "Therapies",
               "formulation": "Herbal formulations", "doctor_consult": "Consultations"}
KIND_ORDER = ["diet", "lifestyle", "yoga", "therapy", "doctor_consult", "formulation"]


@lru_cache
def questionnaire() -> dict:
    return json.loads((_DIR / "questionnaire.json").read_text(encoding="utf-8"))


@lru_cache
def catalogue_seed() -> dict:
    return json.loads((_DIR / "catalogue.json").read_text(encoding="utf-8"))


@lru_cache
def rules() -> dict:
    return json.loads((_DIR / "rules.json").read_text(encoding="utf-8"))


def question(qid: str) -> dict | None:
    return next((q for q in questionnaire()["questions"] if q["id"] == qid), None)


def question_by_role(role: str) -> dict | None:
    return next((q for q in questionnaire()["questions"] if q.get("role") == role), None)


def section_label(section: str | None) -> str | None:
    return (questionnaire().get("sections", {}).get(section or "") or {}).get("label")


def concern_label(concern: str) -> str:
    return rules().get("concern_labels", {}).get(concern, concern.replace("_", " "))
