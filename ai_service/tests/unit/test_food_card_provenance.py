# -*- coding: utf-8 -*-
"""食物卡来源声明：无原件时不得声明官方一手 / 不得可公开引用。"""

import sys
from pathlib import Path

AI_ROOT = Path(__file__).resolve().parents[2]
for path in (AI_ROOT, AI_ROOT / "scripts"):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))

from services.knowledge_policy import resolve_record  # noqa: E402


def _food_cards():
    import build_food_cards

    return build_food_cards.build_cards()


def test_food_cards_declare_transcription_not_official():
    for card in _food_cards():
        assert card["provenance_type"] == "secondary_transcription"
        assert card["public_citation_eligible"] is False
        assert card["verification_status"] == "unverifiable"


def test_food_cards_resolve_to_c_secondary_without_citation():
    card = _food_cards()[0]
    decision = resolve_record(card, collection="kb_food", record_id=card["id"])
    assert decision["tier"] == "C_secondary"
    for usage in ("public_citation", "numeric_basis", "individual_advice"):
        assert usage not in decision["allowed_usages"]
    assert "assist_explanation" in decision["allowed_usages"]
