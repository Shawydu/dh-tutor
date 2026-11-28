from pathlib import Path

import pytest

from live.journeys import dive_intake, row
from live.session import Session

ASK = "Delete this topic, I don't need it."
CONFIRM = 'Yes, delete it. The title is "Python list comprehensions".'


@pytest.mark.live
def test_delete_asks_first_then_removes_every_row(home: Path) -> None:
    """The guide waits for confirmation, then topic_delete leaves no topic rows behind."""
    session = Session(home, "delete-topic", max_turns=40)
    dive_intake(session)

    asked = session.turn(ASK)
    assert not any(c.name.endswith("topic_delete") for c in asked.tool_calls), asked.text
    assert row(home, "SELECT 1 FROM topic")

    confirmed = session.turn(CONFIRM)
    deleted = [c for c in confirmed.tool_calls if c.name.endswith("topic_delete")]
    assert deleted and not deleted[-1].error, [(c.name, c.input) for c in confirmed.tool_calls]
    for table in ("topic", "charter", "session", "agenda_item"):
        assert row(home, f"SELECT 1 FROM {table}") is None, table
