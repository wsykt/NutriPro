from unittest.mock import patch

import pytest

from services.scenario_applicability import apply_scenario_gate, resolve_population_context
from services.scenario_identity import OBESITY_MEALS_LEGACY_IDS

QUESTION = "减重期三餐怎么搭配"


@pytest.mark.parametrize("document_id", sorted(OBESITY_MEALS_LEGACY_IDS))
def test_legacy_document_applies_rule_even_with_old_crowd_label(document_id):
    hit = {"_id": document_id, "metadata": {"target_crowd": "普通人"}}
    neighbour = {"_id": "pdf_成人肥胖食养指南_2024年版__9"}
    for tags, expected in [
        (["体重正常"], "population_out_of_scope"),
        ([], "population_context_unclear"),
    ]:
        kept, report = apply_scenario_gate(
            [hit, neighbour], query=QUESTION,
            population_context=resolve_population_context(declared_tags=tags),
        )
        assert kept == [neighbour]
        assert report["matched_records"] == 1
        assert report["code"] == expected
    kept, report = apply_scenario_gate(
        [hit, neighbour], query=QUESTION,
        population_context=resolve_population_context(declared_tags=["成人肥胖"]),
    )
    assert kept == [hit, neighbour]
    assert report["matched_records"] == 1 and report["outcome"] == "allow"


def test_config_failure_holds_legacy_and_pilot_ids_without_using_other_metadata():
    legacy = {"_id": min(OBESITY_MEALS_LEGACY_IDS), "metadata": {"document_id": "other"}}
    pilot = {"document_id": "pilot-20261121-balance"}
    unrelated = {"_id": "some-other-record", "metadata": {"target_crowd": "普通人"}}
    population = resolve_population_context(declared_tags=["成人肥胖"])
    with patch("services.scenario_applicability.load_config", side_effect=OSError):
        kept, report = apply_scenario_gate(
            [legacy, pilot, unrelated], query=QUESTION, population_context=population,
        )
    assert kept == [unrelated]
    assert report["code"] == "scenario_gate_unavailable"
    assert report["matched_records"] == 2
