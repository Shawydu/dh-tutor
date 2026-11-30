"""The Claude Code hook commands: `deepdive hook user-prompt`, `session-start` and `pre-tool`.

Except pre-tool (which denies on failure), a hook must never block the user's message: any failure
or timeout yields no output and is logged (error class only, never prompt text).
"""

import json
import threading
from collections.abc import Callable
from datetime import UTC, datetime
from uuid import UUID

from deepdive import clock
from deepdive.classify import Classifier, get_classifier
from deepdive.config import load_config
from deepdive.knowledge.store import SqliteKnowledgeStore
from deepdive.ledger.checkpoints import Checkpoints
from deepdive.ledger.context import LedgerContext
from deepdive.ledger.grader import Grader
from deepdive.matcher.matcher import Matcher
from deepdive.paths import Paths
from deepdive.store.db import Database
from deepdive.store.enums import QuestionAsker
from deepdive.store.repos import Store

TIMEOUT = 8.0  # seconds; Claude Code's own limit for the hook is set a little higher
RECENT = 5
STUDENT_NAMES = {"curious", "skeptic"}
FALLBACK = "Matcher unavailable. If this message is a question, call question_record."


def _context(text: str) -> str:
    return json.dumps(
        {"hookSpecificOutput": {"hookEventName": "UserPromptSubmit", "additionalContext": text}}
    )


def _decision(allow: bool, reason: str) -> str:
    return json.dumps(
        {
            "hookSpecificOutput": {
                "hookEventName": "PreToolUse",
                "permissionDecision": "allow" if allow else "deny",
                "permissionDecisionReason": reason,
            }
        }
    )


class Hooks:
    def __init__(self, paths: Paths, classifier: Classifier | None = None) -> None:
        self.paths = paths
        self.classifier = classifier  # tests pass a fake, like create_server

    def user_prompt(self, raw: str) -> str:
        """The hook's stdout for a UserPromptSubmit payload; empty when there is nothing to add."""
        attached: list[bool] = []
        out = self._guarded("user-prompt", lambda: self._user_prompt(raw, attached))
        # the matcher failed for a live session: tell the guide so it records the question itself
        return out or (_context(FALLBACK) if attached else "")

    def session_start(self, raw: str) -> str:
        """The plain-text brief for a SessionStart payload."""
        return self._guarded("session-start", self._brief)

    def pre_tool(self, raw: str) -> str:
        """The PreToolUse decision for the built-in web tools: WebSearch counts against the
        session's search budget, WebFetch passes. Fails closed (deny) on any error."""
        try:
            payload = json.loads(raw)
            if payload.get("tool_name") not in ("WebSearch", "WebFetch"):
                return _decision(False, "deepdive only gates WebSearch and WebFetch.")
            self.paths.ensure_dirs()
            with Database(self.paths.db) as db:
                db.migrate()
                store = Store(db)
                link = store.agent_sessions.get(UUID(payload["session_id"]))
                session = store.sessions.get(link.session_id) if link else None
                if session is None or session.ended_at is not None:
                    return _decision(False, "No open deepdive session: start one with /dive first.")
                limit = load_config(self.paths.config).search.session_budget
                if payload.get("tool_name") == "WebSearch" and not store.sessions.spend_search(
                    session.id, limit
                ):
                    return _decision(False, f"Search budget spent ({limit} per session).")
                if payload.get("tool_name") == "WebFetch":
                    # shortcut: recorded before the fetch runs, so a denied or failed fetch still
                    # counts as opened; move to a PostToolUse hook if agents cite unread pages.
                    store.sessions.record_fetch(
                        session.id, payload["tool_input"]["url"], clock.now()
                    )
            return _decision(True, "counted against the session search budget")
        except Exception as exc:
            self._log("pre-tool", type(exc).__name__)
            return _decision(False, "deepdive could not check the search budget.")

    def agent_gate(self, raw: str) -> str:
        """The PreToolUse decision for the Agent tool: a student subagent may run only when it is
        the open checkpoint's student. Other subagents pass; any error lets the call through."""
        try:
            payload = json.loads(raw)
            student = payload.get("tool_input", {}).get("subagent_type")
            if student not in STUDENT_NAMES:
                return _decision(True, "not a student")
            with Database(self.paths.db) as db:
                db.migrate()
                store = Store(db)
                link = store.agent_sessions.get(UUID(payload["session_id"]))
                session = store.sessions.get(link.session_id) if link else None
                if session is None or session.ended_at is not None:
                    return _decision(True, "no open deepdive session")
                checkpoint = store.checkpoints.waiting(session.id)
                if checkpoint is None or checkpoint.question_id is not None:
                    return _decision(
                        False, "No student checkpoint is open: agenda_done opens it (section 9)."
                    )
                if checkpoint.student != student:
                    return _decision(
                        False, f"The engine picked the {checkpoint.student} student for this one."
                    )
            return _decision(True, "the picked student")
        except Exception as exc:
            self._log("agent-gate", type(exc).__name__)
            return _decision(True, "deepdive could not check the checkpoint")

    def post_tool(self, raw: str) -> str:
        """PostToolUse for session_start: link Claude's session to the engine session it opened."""
        try:
            payload = json.loads(raw)
            engine_id = UUID(json.loads(payload["tool_response"])["id"])
            self.paths.ensure_dirs()
            with Database(self.paths.db) as db:
                db.migrate()
                Store(db).agent_sessions.attach(
                    UUID(payload["session_id"]), engine_id, at=clock.now()
                )
        except Exception as exc:
            self._log("post-tool", type(exc).__name__)
        return ""

    def _user_prompt(self, raw: str, attached: list[bool]) -> str:
        payload = json.loads(raw)
        prompt: str = payload["prompt"]
        # A slash command is not a question; neither is a background agent's completion notice,
        # which Claude Code delivers as a prompt.
        # shortcut: matches the notice by its opening tag; revisit if the payload ever flags it.
        if not prompt.strip() or prompt.lstrip().startswith(("/", "<task-notification>")):
            return ""
        self.paths.ensure_dirs()
        with Database(self.paths.db) as db:
            db.migrate()  # a fresh home has no tables until the MCP server has run
            store = Store(db)
            link = store.agent_sessions.get(UUID(payload["session_id"]))
            session = store.sessions.get(link.session_id) if link else None
            if session is None or session.ended_at is not None:
                return ""
            if store.charters.get_latest(session.topic_id) is None:  # still scoping
                return ""
            attached.append(True)
            config = load_config(self.paths.config)
            classifier = self.classifier or get_classifier(config, live_session=True)
            knowledge = SqliteKnowledgeStore(db)
            matcher = Matcher(store, classifier, config, knowledge)
            ctx = LedgerContext(db=db, paths=self.paths)
            grader = Grader(ctx, config.classifier.auto_threshold, classifier)
            reply = Checkpoints(ctx, grader, matcher, classifier).read_reply(session.id, prompt)
            if reply and reply[1]:  # the learner's pick or answer: not a question to match
                return _context(reply[0])
            result = matcher.match(prompt, session.topic_id, QuestionAsker.USER, session.id)
        context = result.render_context()
        if reply:
            context = f"{reply[0]}\n{context}"
        return json.dumps(
            {
                "hookSpecificOutput": {
                    "hookEventName": "UserPromptSubmit",
                    "additionalContext": context,
                }
            }
        )

    def _brief(self) -> str:
        self.paths.ensure_dirs()
        with Database(self.paths.db) as db:
            db.migrate()
            topics = Store(db).topics.overview()
        if not topics:
            return "deepdive: no topics yet. Start one with /dive <topic>."
        epoch = datetime.min.replace(tzinfo=UTC)
        recent = sorted(topics, key=lambda t: t.last_session_at or epoch, reverse=True)[:RECENT]
        lines = ["deepdive: recent topics"]
        for t in recent:
            when = t.last_session_at.date().isoformat() if t.last_session_at else "no sessions"
            lines.append(f"- {t.title} ({t.status}, last session {when})")
        lines.append(f"Continue the most recent with: /resume {recent[0].title}")
        return "\n".join(lines)

    def _guarded(self, name: str, work: Callable[[], str]) -> str:
        """Run `work` in a daemon thread for at most TIMEOUT seconds; "" on error or timeout."""
        out: list[str] = []

        def target() -> None:
            try:
                out.append(work())
            except Exception as exc:
                self._log(name, type(exc).__name__)

        thread = threading.Thread(target=target, daemon=True)
        thread.start()
        # shortcut: a timed-out match may still commit late, so a guide that also records makes a
        # rare duplicate question; upgrade (cancel or dedupe) if duplicates show up.
        thread.join(TIMEOUT)
        if thread.is_alive():
            self._log(name, "timeout")
        return out[0] if out else ""

    def _log(self, name: str, what: str) -> None:
        try:
            self.paths.ensure_dirs()
            with (self.paths.logs / "hooks.log").open("a", encoding="utf-8") as log:
                log.write(f"{clock.now_iso()} {name} {what}\n")
        except OSError:
            pass  # a hook that cannot log must still not block the message
