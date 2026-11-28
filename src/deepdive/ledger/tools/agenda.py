from typing import Any

from deepdive.ledger.errors import InvalidInputError
from deepdive.ledger.limits import Id, Level
from deepdive.ledger.tools._common import Tools
from deepdive.store.enums import AgendaItemStatus
from deepdive.store.models import AgendaItem


class AgendaTools(Tools):
    async def agenda_next(self, topic_id: Id) -> dict[str, Any]:
        """The first open agenda item with its concepts, or null when every item is done."""
        self.ctx.store.topics.require(topic_id)
        item = self.ctx.store.agenda.next_open(topic_id)
        return {"item": self._with_concepts(item) if item else None}

    async def agenda_done(
        self, session_id: Id, item_id: Id, known: Level | None = None
    ) -> dict[str, Any]:
        """Mark an agenda item done. With `known` (0-4) the learner already knows it: also records
        their self-rating on each of the item's concepts."""
        store = self.ctx.store
        with store.db.transaction():
            before = store.agenda.require(item_id)
            if before.topic_id != store.sessions.require(session_id).topic_id:
                raise InvalidInputError("item_id must be on the session's topic's agenda")
            concepts = store.concepts.for_agenda_item(item_id)
            rate = known is not None and before.status != AgendaItemStatus.DONE  # rate once
            if rate and not concepts:
                raise InvalidInputError(
                    "this item has no concepts to rate: call charter_write again with concepts"
                )
            item = store.agenda.mark_done(item_id, session_id=session_id)
            out = item.model_dump(mode="json")
            if rate:
                assert known is not None
                out["self_rated"] = [
                    {"concept": self._self_rate(c.name, known, session_id), "level": known}
                    for c in concepts
                ]
        return out

    def _with_concepts(self, item: AgendaItem) -> dict[str, Any]:
        names = [c.name for c in self.ctx.store.concepts.for_agenda_item(item.id)]
        return {**item.model_dump(mode="json"), "concepts": names}
