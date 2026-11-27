import json
from pathlib import Path

import pytest

from live.journeys import dive_intake, row
from live.session import Session

SKIP = "I already know the first item on the agenda well, please skip it."
KNOWLEDGE = "/knowledge"


@pytest.mark.live
def test_self_rating_skips_the_item_and_shows_in_knowledge(home: Path) -> None:
    """Skipping a known agenda item rates its concepts, and /knowledge lists them at that level."""
    session = Session(home, "self-rating", max_turns=40)
    dive_intake(session)

    skip = session.turn(SKIP)
    rated = [
        c
        for c in skip.tool_calls
        if c.name.endswith("agenda_done") and c.input.get("known", -1) >= 3
    ]
    assert rated and not rated[-1].error, [(c.name, c.input) for c in skip.tool_calls]

    view = session.turn(KNOWLEDGE)
    assert any(c.name.endswith("knowledge_view") for c in view.tool_calls)
    # the item's stored concepts, as the engine normalised them
    concepts = [r["concept"] for r in json.loads(rated[-1].result)["self_rated"]]
    assert any(c.lower() in view.text.lower() for c in concepts), (concepts, view.text)
    # one self-rating (weight 0.3) is the only evidence, so the level is the rating itself
    for concept in concepts:
        state = row(
            home,
            "SELECT level FROM knowledge_state JOIN concept ON id = concept_id WHERE name = ?",
            concept,
        )
        assert state and state[0] >= 2, (concept, state)
