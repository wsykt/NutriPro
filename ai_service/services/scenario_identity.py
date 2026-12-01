"""Stable identities for the adult obesity meals evidence rule."""

OBESITY_MEALS_PILOT_PREFIX = "pilot-20261121-"
# docs/295: draft and approved aliases share these four document IDs.
OBESITY_MEALS_LEGACY_IDS = frozenset({
    "pdf_成人肥胖食养指南_2024年版__2",
    "pdf_成人肥胖食养指南_2024年版__5",
    "pdf_成人肥胖食养指南_2024年版__7",
    "pdf_成人肥胖食养指南_2024年版__8",
})


def document_ids(hit):
    """Preserve the retrieval ID and registry/card IDs when both are present."""
    metadata = hit.get("metadata")
    if not isinstance(metadata, dict):
        metadata = {}
    return tuple(str(value) for value in (
        hit.get("_id"), hit.get("document_id"), metadata.get("_document_id"),
        metadata.get("document_id"), metadata.get("id"),
    ) if value)


def is_obesity_meals_record(hit):
    return any(value in OBESITY_MEALS_LEGACY_IDS or value.startswith(OBESITY_MEALS_PILOT_PREFIX)
               for value in document_ids(hit))
