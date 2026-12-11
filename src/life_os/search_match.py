"""How well a conversation search hit matched: the match fields its row keeps."""

from __future__ import annotations

from typing import Any, Dict

# fleet-config's conversation_search names these, best first.
MATCH_TIERS = ("exact", "partial", "similar", "closest")


def match_fields(row: Dict[str, Any]) -> Dict[str, Any]:
    """``tier`` and ``match_tier`` of a search hit, each only when well-formed.

    An index row has neither, so it gets neither.
    """
    fields: Dict[str, Any] = {}
    tier = row.get("tier")
    if isinstance(tier, int) and not isinstance(tier, bool):
        fields["tier"] = tier
    if row.get("match_tier") in MATCH_TIERS:
        fields["match_tier"] = row["match_tier"]
    return fields
