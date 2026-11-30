from datetime import datetime
from uuid import UUID

from deepdive.store.enums import CheckpointChoice, CheckpointStudent
from deepdive.store.errors import SessionNotFoundError
from deepdive.store.ids import new_id
from deepdive.store.models import Checkpoint
from deepdive.store.repos._common import IdRepo
from deepdive.store.repos.questions import QuestionRepo


class CheckpointRepo(IdRepo[Checkpoint]):
    table = "checkpoint"
    model = Checkpoint
    not_found = SessionNotFoundError  # looked up by session; no id is ever passed in from outside

    def open(self, session_id: UUID, student: CheckpointStudent, *, at: datetime) -> Checkpoint:
        self._check_session(session_id)
        checkpoint_id = new_id()
        self.conn.execute(
            "INSERT INTO checkpoint (id, session_id, student, opened_at) VALUES (?, ?, ?, ?)",
            (checkpoint_id, session_id, student, at),
        )
        return self.require(checkpoint_id)

    def waiting(self, session_id: UUID) -> Checkpoint | None:
        """The session's checkpoint that is not closed yet."""
        return self._one(
            "WHERE session_id = ? AND chosen_at IS NULL ORDER BY id DESC", (session_id,)
        )

    def last_student(self, topic_id: UUID) -> CheckpointStudent | None:
        """The student of the topic's newest checkpoint, over all its sessions."""
        found = self._one(
            "JOIN session ON session.id = checkpoint.session_id WHERE session.topic_id = ?"
            " ORDER BY checkpoint.id DESC",
            (topic_id,),
        )
        return found.student if found else None

    def attach_question(self, checkpoint_id: UUID, question_id: UUID) -> Checkpoint:
        self.conn.execute(
            "UPDATE checkpoint SET question_id = ? WHERE id = ?", (question_id, checkpoint_id)
        )
        return self.require(checkpoint_id)

    def set_choice(self, checkpoint_id: UUID, choice: CheckpointChoice) -> Checkpoint:
        """Record the pick without closing: the learner's answer is still to come."""
        self.conn.execute("UPDATE checkpoint SET choice = ? WHERE id = ?", (choice, checkpoint_id))
        return self.require(checkpoint_id)

    def close(
        self, checkpoint_id: UUID, choice: CheckpointChoice | None, *, at: datetime
    ) -> Checkpoint:
        self.conn.execute(
            "UPDATE checkpoint SET choice = ?, chosen_at = ? WHERE id = ?",
            (choice, at, checkpoint_id),
        )
        return self.require(checkpoint_id)

    def drop(self, checkpoint: Checkpoint, *, at: datetime) -> Checkpoint:
        """Close the checkpoint and delete its held question: nothing is kept. Runs in the
        caller's transaction."""
        closed = self.close(checkpoint.id, CheckpointChoice.DROP, at=at)
        if checkpoint.question_id is not None:
            self.conn.execute(
                "UPDATE checkpoint SET question_id = NULL WHERE id = ?", (checkpoint.id,)
            )
            QuestionRepo(self.db).delete(checkpoint.question_id)
        return closed.model_copy(update={"question_id": None})
