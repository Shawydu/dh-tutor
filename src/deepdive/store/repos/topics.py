import sqlite3
from uuid import UUID

from deepdive.store.enums import TopicStatus
from deepdive.store.errors import ChildDepthError, TopicNotFoundError
from deepdive.store.ids import new_id
from deepdive.store.models import Topic, TopicNode, TopicOverview, TopicStats
from deepdive.store.repos._common import IdRepo

_QUESTIONS = "(SELECT id FROM question WHERE topic_id = :t)"
_CLAIMS = "(SELECT id FROM claim WHERE topic_id = :t)"
_ITEMS = "(SELECT id FROM agenda_item WHERE topic_id = :t)"
_SESSIONS = "(SELECT id FROM session WHERE topic_id = :t)"
# Rows outside the topic (shared sources, other topics' rows written in its sessions) outlive it:
# only their session link is cut.
_UNLINK = [
    f"UPDATE {table} SET session_id = NULL WHERE session_id IN {_SESSIONS}"
    for table in ("source", "evidence", "claim", "question", "agenda_item", "charter")
]
# Children before parents so foreign keys hold; question_fts goes with `question` (its trigger).
_DELETES = {
    "question_edge": f"from_id IN {_QUESTIONS} OR to_id IN {_QUESTIONS}",
    "question_concept": f"question_id IN {_QUESTIONS}",
    "rubric": f"question_id IN {_QUESTIONS}",
    "frontier": f"topic_id = :t OR question_id IN {_QUESTIONS}",
    "evidence": f"claim_id IN {_CLAIMS}",
    "claim_concept": f"claim_id IN {_CLAIMS}",
    "claim": "topic_id = :t",
    "agenda_item_concept": f"agenda_item_id IN {_ITEMS}",
    "agenda_item": "topic_id = :t",
    "checkpoint": f"session_id IN {_SESSIONS}",
    "question": "topic_id = :t",
    "agent_session": f"session_id IN {_SESSIONS}",
    "session_fetched_url": f"session_id IN {_SESSIONS}",
    "charter": "topic_id = :t",
    "session": "topic_id = :t",
    "discovery": "topic_id = :t",
    "probe_topic": "topic_id = :t",
    "poc_project": "topic_id = :t",
    "topic": "id = :t",
}


class TopicRepo(IdRepo[Topic]):
    table = "topic"
    model = Topic
    not_found = TopicNotFoundError

    def _check_parent(self, parent_id: UUID) -> None:
        parent = self.get(parent_id)
        if parent is None:
            raise TopicNotFoundError(parent_id)
        if parent.parent_topic_id is not None:
            raise ChildDepthError(
                f"topic {parent_id} is itself a child; child topics are one level deep"
            )

    def create(
        self,
        title: str,
        *,
        parent_topic_id: UUID | None = None,
        status: TopicStatus = TopicStatus.SCOPING,
    ) -> Topic:
        if parent_topic_id is not None:
            self._check_parent(parent_topic_id)
        topic_id = new_id()
        try:
            self.conn.execute(
                "INSERT INTO topic (id, title, parent_topic_id, status) VALUES (?, ?, ?, ?)",
                (topic_id, title, parent_topic_id, status),
            )
        except sqlite3.IntegrityError as err:
            if "one level deep" in str(err):  # the trigger, if a concurrent write beat the check
                raise ChildDepthError(str(err)) from err
            raise
        return self.require(topic_id)

    def delete(self, topic_id: UUID) -> dict[str, int]:
        """Remove the topic and everything it owns; returns the row count per table. Runs in the
        caller's transaction. The caller checks for child topics."""
        for sql in _UNLINK:
            self.conn.execute(sql, {"t": topic_id})
        counts = {
            table: self.conn.execute(f"DELETE FROM {table} WHERE {where}", {"t": topic_id}).rowcount
            for table, where in _DELETES.items()
        }
        return {table: n for table, n in counts.items() if n}

    def list_all(self) -> list[TopicNode]:
        """Top-level topics (pinned first), each with its children."""
        children: dict[UUID, list[Topic]] = {}
        for child in self._many("WHERE parent_topic_id IS NOT NULL ORDER BY id"):
            assert child.parent_topic_id is not None
            children.setdefault(child.parent_topic_id, []).append(child)
        roots = self._many("WHERE parent_topic_id IS NULL ORDER BY pinned DESC, id")
        return [TopicNode(**t.model_dump(), children=children.get(t.id, [])) for t in roots]

    def list_by_status(self, status: TopicStatus) -> list[Topic]:
        """Topics (children too) in this status, pinned first."""
        return self._many("WHERE status = ? ORDER BY pinned DESC, id", (status,))

    def set_status(self, topic_id: UUID, status: TopicStatus) -> Topic:
        self.require(topic_id)
        self.conn.execute("UPDATE topic SET status = ? WHERE id = ?", (status, topic_id))
        return self.require(topic_id)

    def _set_pinned(self, topic_id: UUID, pinned: bool) -> Topic:
        self.require(topic_id)
        self.conn.execute("UPDATE topic SET pinned = ? WHERE id = ?", (int(pinned), topic_id))
        return self.require(topic_id)

    def pin(self, topic_id: UUID) -> Topic:
        return self._set_pinned(topic_id, True)

    def unpin(self, topic_id: UUID) -> Topic:
        return self._set_pinned(topic_id, False)

    def overview(self) -> list[TopicOverview]:
        """Top-level topics (pinned, then most recently active counting their children's sessions)
        with per-topic counts and their children, in one query."""
        rows = self.conn.execute(
            "SELECT id, title, parent_topic_id, status, pinned,"
            " (SELECT MAX(version) FROM charter WHERE topic_id = t.id),"
            " (SELECT COUNT(*) FROM agenda_item WHERE topic_id = t.id AND status = 'done'),"
            " (SELECT COUNT(*) FROM agenda_item WHERE topic_id = t.id),"
            " (SELECT COUNT(*) FROM question WHERE topic_id = t.id AND status = 'open'),"
            " (SELECT COUNT(*) FROM question WHERE topic_id = t.id AND status = 'parked'),"
            " (SELECT MAX(started_at) FROM session WHERE topic_id = t.id) AS last_session_at"
            " FROM topic t ORDER BY pinned DESC,"
            " (SELECT MAX(s.started_at) FROM session s JOIN topic c ON c.id = s.topic_id"
            "  WHERE c.id = t.id OR c.parent_topic_id = t.id) DESC, id DESC"
        ).fetchall()
        stats = [
            TopicStats.model_validate(dict(zip(TopicStats.model_fields, r, strict=True)))
            for r in rows
        ]
        children: dict[UUID, list[TopicStats]] = {}
        for s in stats:
            if s.parent_topic_id is not None:
                children.setdefault(s.parent_topic_id, []).append(s)
        return [
            TopicOverview(**s.model_dump(), children=children.get(s.id, []))
            for s in stats
            if s.parent_topic_id is None
        ]
