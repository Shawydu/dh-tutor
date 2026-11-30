from typing import Any

from deepdive.ledger.checkpoints import Checkpoints
from deepdive.ledger.context import LedgerContext
from deepdive.ledger.limits import Concepts, Facets, Id, Items, Summary, Text
from deepdive.ledger.tools._common import Tools
from deepdive.store.enums import CheckpointChoice


class CheckpointTools(Tools):
    """The student checkpoint after an agenda item. The engine picks the student and records the
    learner's choice from their reply; these tools open it, hold the question and are the
    fallback when the engine could not read the reply."""

    def __init__(self, ctx: LedgerContext, checkpoints: Checkpoints) -> None:
        super().__init__(ctx)
        self.checkpoints = checkpoints

    async def checkpoint_open(self, session_id: Id) -> dict[str, Any]:
        """Open a checkpoint (agenda_done without `known` already does) and get the student to
        call. Refused when student mode is off or a checkpoint waits for the learner."""
        return self.checkpoints.open(session_id)

    async def checkpoint_ask(
        self,
        session_id: Id,
        question: Text,
        concepts: Concepts,
        key_points: Facets,
        misconceptions: Items,
    ) -> dict[str, Any]:
        """Hold the student's question: 1-4 concept names it touches, the key points a good
        answer covers and the misconceptions to watch for. Returns the exact `text` to show the
        learner, options included."""
        return self.checkpoints.ask(session_id, question, concepts, key_points, misconceptions)

    async def checkpoint_choose(
        self, session_id: Id, choice: CheckpointChoice, answer_text: Summary | None = None
    ) -> dict[str, Any]:
        """Record the learner's choice only when the engine did not (its hook reads their reply
        first). `answer` with `answer_text` grades the answer."""
        return self.checkpoints.choose(session_id, choice, answer_text)
