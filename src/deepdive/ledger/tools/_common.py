"""The base class the tool classes share: the context, tool registration, shared helpers."""

import inspect
from typing import Any
from uuid import UUID

from mcp.server.mcpserver import MCPServer

from deepdive.knowledge.update import record
from deepdive.ledger.context import LedgerContext
from deepdive.ledger.errors import InvalidInputError
from deepdive.store.enums import KnowledgeEvidenceKind


class Tools:
    """A group of ledger tools: every public `async def` a subclass itself defines is one MCP tool.

    Tool classes subclass `Tools` directly; tools inherited from a further subclass are not seen.
    """

    def __init__(self, ctx: LedgerContext) -> None:
        self.ctx = ctx

    def register(self, server: MCPServer[None], only: set[str] | None = None) -> None:
        """Register the tools, or just those named in `only` (the probe's narrower toolset)."""
        # vars() keeps definition order and skips inherited members
        for name, member in vars(type(self)).items():
            if not name.startswith("_") and inspect.iscoroutinefunction(member):
                if only is not None and name not in only:
                    continue
                server.tool()(getattr(self, name))

    def _self_rate(self, concept: str, level: int, session_id: UUID | None = None) -> str:
        """Record a self-rating for the concept (created when new); returns its normalised name.
        Writes run in the caller's transaction."""
        found = self.ctx.store.concepts.ensure([concept])
        if not found:
            raise InvalidInputError("concept must not be blank")
        record(
            self.ctx.knowledge, found[0].id, KnowledgeEvidenceKind.SELF_RATING,
            self.ctx.now(), level=level, session_id=session_id,
        )  # fmt: skip
        return found[0].name

    def _tag(self, question_id: UUID, concepts: list[str] | None) -> None:
        """Tag a question with concept names (none: no-op)."""
        # shortcut: callers commit the question first, so a crash between leaves it untagged; the
        # guide can re-tag with concept_tag. Wrap the caller in one transaction if that shows up
        if concepts:
            with self.ctx.store.db.transaction():
                self.ctx.store.concepts.tag_question(question_id, concepts, self.ctx.now())

    def _claims_with_sources(self, topic_id: UUID) -> list[dict[str, Any]]:
        """The topic's claims, each with its cited sources as `{id, url}`."""
        store = self.ctx.store
        cited: dict[str, dict[str, dict[str, str | None]]] = {}
        for e in store.evidence.list_for_topic(topic_id):
            s = store.sources.get(e.source_id)
            sid = str(e.source_id)
            cited.setdefault(str(e.claim_id), {})[sid] = {"id": sid, "url": s.url if s else None}
        return [
            {
                "id": str(c.id),
                "text": c.text,
                "status": c.status,
                "sources": list(cited.get(str(c.id), {}).values()),
            }
            for c in store.claims.list_for_topic(topic_id)
        ]
