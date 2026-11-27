from typing import Any

from deepdive.ledger.errors import InvalidInputError
from deepdive.ledger.limits import CONCEPT_MAX, Facets, Id, Level
from deepdive.ledger.tools._common import Tools
from deepdive.store.enums import AgendaItemStatus


class AgendaTools(Tools):
    async def agenda_set(self, session_id: Id, topic_id: Id, facets: Facets) -> dict[str, Any]:
        """Replace the topic's agenda with these facets, all open, in the order given."""
        items = self.ctx.store.agenda.replace_items(topic_id, facets, session_id=session_id)
        return {"items": [i.model_dump(mode="json") for i in items]}

    async def agenda_next(self, topic_id: Id) -> dict[str, Any]:
        """The first open agenda item, or null when every item is done."""
        self.ctx.store.topics.require(topic_id)
        item = self.ctx.store.agenda.next_open(topic_id)
        return {"item": item.model_dump(mode="json") if item else None}

    async def agenda_done(
        self, session_id: Id, item_id: Id, known: Level | None = None
    ) -> dict[str, Any]:
        """Mark an agenda item done. With `known` (0-4) the learner already knows it: also records
        their self-rating for the item's facet."""
        with self.ctx.store.db.transaction():
            before = self.ctx.store.agenda.require(item_id)
            if before.topic_id != self.ctx.store.sessions.require(session_id).topic_id:
                raise InvalidInputError("item_id must be on the session's topic's agenda")
            item = self.ctx.store.agenda.mark_done(item_id, session_id=session_id)
            out = item.model_dump(mode="json")
            if known is not None and before.status != AgendaItemStatus.DONE:  # rate once
                # shortcut: a facet over CONCEPT_MAX is cut, not summarised; upgrade if names clash
                name = self._self_rate(item.facet[:CONCEPT_MAX], known)
                out["self_rated"] = {"concept": name, "level": known}
        return out
