"""The student checkpoint (design: "Student checkpoints"): the engine picks the student, holds the
question and records the learner's choice. Real SQLite, in-process MCP client, fake classifier."""

import json
import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import pytest
from test_hooks import AGENT, attach, payload
from test_ledger_server import Ledger

from deepdive import clock
from deepdive.adapters.claude_code.hooks import Hooks
from deepdive.classify import Answer, ClassifyResult, Question
from deepdive.ledger.server import create_server
from deepdive.paths import Paths
from deepdive.store.db import Database
from deepdive.store.repos import Store

ASK = {
    "question": "Why does a for loop copy nothing?",
    "concepts": ["iteration"],
    "key_points": ["it rebinds the name each pass"],
    "misconceptions": ["the loop copies the list"],
}


class Scripted:
    """Questions are in scope and new; `pick` is the reply's option; `grade` the grade."""

    def __init__(self, pick: str = "none", grade: str = "correct") -> None:
        self.pick, self.grade = pick, grade

    def classify(self, state: str, questions: dict[str, Question]) -> ClassifyResult:
        def answer(key: str) -> Answer:
            if key == "pick":
                return Answer(probs={self.pick: 0.99, "x": 0.01})
            if key == "grade":
                return Answer(probs={self.grade: 0.99, "x": 0.01})
            return Answer(probs={"yes" if key == "is_question" else "in": 0.99, "x": 0.01})

        return ClassifyResult(answers={k: answer(k) for k in questions}, provider="fake")


def _ledger(tmp_path: Path, pick: str = "none") -> Ledger:
    paths = Paths(tmp_path)
    return Ledger(create_server(paths, classifier=Scripted(pick)), paths)


def _item(ledger: Ledger, mode: str = "both", n: int = 2) -> tuple[str, list[str]]:
    """A session on a chartered topic with `n` agenda items; returns (session id, item ids)."""
    topic = ledger.call("topic_create", title="Loops")
    sid = ledger.call("session_start", topic_id=topic["id"])["id"]
    ledger.call("session_student_mode_set", session_id=sid, mode=mode)
    facets = [{"facet": f"F{i}", "concepts": [f"c{i}"]} for i in range(n)]
    got = ledger.call(
        "charter_write", session_id=sid, topic_id=topic["id"], core_questions=["q"],
        in_scope=facets, parked=[], done_when="d",
    )  # fmt: skip
    return sid, [i["id"] for i in got["agenda"]]


def _checkpoint(ledger: Ledger, sid: str, item: str) -> dict[str, Any]:
    checkpoint: dict[str, Any] = ledger.call("agenda_done", session_id=sid, item_id=item)[
        "checkpoint"
    ]
    return checkpoint


def _asked(ledger: Ledger, sid: str, item: str) -> dict[str, Any]:
    _checkpoint(ledger, sid, item)
    return ledger.call("checkpoint_ask", session_id=sid, **ASK)


def _question(ledger: Ledger, qid: str) -> tuple[str, str]:
    with closing(sqlite3.connect(ledger.paths.db)) as conn:
        row = conn.execute("SELECT status, asker FROM question WHERE id = ?", (qid,)).fetchone()
    return (row[0], row[1])


def test_both_mode_alternates_the_students_curious_first(tmp_path: Path) -> None:
    """In `both` mode the engine picks curious, then skeptic for the next checkpoint."""
    ledger = _ledger(tmp_path)
    sid, (first, second) = _item(ledger)
    one = _asked(ledger, sid, first)
    ledger.call("checkpoint_choose", session_id=sid, choice="drop")
    two = _asked(ledger, sid, second)
    assert (one["student"], two["student"]) == ("curious", "skeptic")


def test_a_single_student_mode_always_picks_that_student(tmp_path: Path) -> None:
    """Mode skeptic picks the skeptic every time."""
    ledger = _ledger(tmp_path)
    sid, (first, second) = _item(ledger, "skeptic")
    assert _checkpoint(ledger, sid, first)["student"] == "skeptic"
    ledger.call("checkpoint_ask", session_id=sid, **ASK)
    ledger.call("checkpoint_choose", session_id=sid, choice="drop")
    assert _checkpoint(ledger, sid, second)["student"] == "skeptic"


def test_mode_off_opens_no_checkpoint(tmp_path: Path) -> None:
    """With student mode off agenda_done opens nothing and checkpoint_open refuses."""
    ledger = _ledger(tmp_path)
    sid, (item, _) = _item(ledger, "off")
    assert "checkpoint" not in ledger.call("agenda_done", session_id=sid, item_id=item)
    assert ledger.call("checkpoint_open", session_id=sid)["error"] == "invalid_input"


def test_known_item_opens_no_checkpoint(tmp_path: Path) -> None:
    """agenda_done(known) rates the item and skips the checkpoint."""
    ledger = _ledger(tmp_path)
    sid, (item, _) = _item(ledger)
    assert "checkpoint" not in ledger.call("agenda_done", session_id=sid, item_id=item, known=4)


def test_a_second_checkpoint_is_refused_while_one_waits(tmp_path: Path) -> None:
    """With the student's question waiting for the learner, checkpoint_open and the next
    agenda_done do not open another."""
    ledger = _ledger(tmp_path)
    sid, (first, second) = _item(ledger)
    _asked(ledger, sid, first)
    assert ledger.call("checkpoint_open", session_id=sid)["error"] == "invalid_input"
    assert "checkpoint" not in ledger.call("agenda_done", session_id=sid, item_id=second)


def test_ask_holds_the_question_pending_and_returns_the_text(tmp_path: Path) -> None:
    """The question is stored pending (invisible to the probe) with the four options in the text."""
    ledger = _ledger(tmp_path)
    sid, (item, _) = _item(ledger)
    asked = _asked(ledger, sid, item)
    assert _question(ledger, asked["question_id"]) == ("pending", "curious")
    assert asked["text"].startswith("The curious student asks: ")
    assert "3. Skip it, but keep it for the overnight probe" in asked["text"]


@pytest.mark.parametrize(
    ("choice", "status"), [("pass", "answered"), ("keep", "open")], ids=["pass", "keep"]
)
def test_choice_settles_the_question(tmp_path: Path, choice: str, status: str) -> None:
    """pass closes the question as answered; keep leaves it open (never parked) for the probe."""
    ledger = _ledger(tmp_path)
    sid, (item, _) = _item(ledger)
    asked = _asked(ledger, sid, item)
    ledger.call("checkpoint_choose", session_id=sid, choice=choice)
    assert _question(ledger, asked["question_id"]) == (status, "curious")
    assert ledger.count("knowledge_evidence") == 0


def test_drop_stores_nothing(tmp_path: Path) -> None:
    """drop removes the question and its rubric and tags: nothing of it remains."""
    ledger = _ledger(tmp_path)
    sid, (item, _) = _item(ledger)
    _asked(ledger, sid, item)
    ledger.call("checkpoint_choose", session_id=sid, choice="drop")
    assert [ledger.count(t) for t in ("question", "rubric", "question_concept")] == [0, 0, 0]


def test_answer_grades_and_records_student_evidence(tmp_path: Path) -> None:
    """answer with text grades against the rubric, adds answered_student_q evidence and closes."""
    ledger = _ledger(tmp_path)
    sid, (item, _) = _item(ledger)
    asked = _asked(ledger, sid, item)
    got = ledger.call(
        "checkpoint_choose", session_id=sid, choice="answer", answer_text="it rebinds"
    )
    assert got["graded"]["grade"] == "correct"
    assert _question(ledger, asked["question_id"])[0] == "answered"
    assert ledger.count("knowledge_evidence WHERE kind = 'answered_student_q'") == 1


def test_ending_the_session_drops_a_waiting_checkpoint(tmp_path: Path) -> None:
    """An unanswered checkpoint is dropped at session_end; no question is left behind."""
    ledger = _ledger(tmp_path)
    sid, (item, _) = _item(ledger)
    _asked(ledger, sid, item)
    ledger.call("session_end", session_id=sid, summary="stopped")
    assert ledger.count("question") == 0


@pytest.mark.parametrize("tool", ["question_record", "question_submit"])
@pytest.mark.parametrize("asker", ["curious", "skeptic"])
def test_students_cannot_ask_through_the_question_tools(
    tmp_path: Path, tool: str, asker: str
) -> None:
    """A student's question has one way in: checkpoint_ask."""
    ledger = _ledger(tmp_path)
    topic = ledger.call("topic_create", title="Loops")
    sid = ledger.call("session_start", topic_id=topic["id"])["id"]
    got = ledger.call(tool, session_id=sid, topic_id=topic["id"], asker=asker, text="why?")
    assert got["error"] == "invalid_input"
    assert ledger.count("question") == 0


# --- the hook reads the learner's reply -------------------------------------------------------


def _attach(paths: Paths, sid: str) -> None:
    with Database(paths.db) as db:
        Store(db).agent_sessions.attach(UUID(AGENT), UUID(sid), at=clock.now())


def _hooked(tmp_path: Path) -> tuple[Paths, Ledger, str, str]:
    """A session the hook reads (agent id attached) with curious's question waiting."""
    paths = Paths(tmp_path)
    ledger = Ledger(create_server(paths, classifier=Scripted()), paths)
    sid, (item, _) = _item(ledger)
    asked = _asked(ledger, sid, item)
    _attach(paths, sid)
    return paths, ledger, sid, asked["question_id"]


@pytest.mark.parametrize(
    ("reply", "pick", "status"),
    [
        ("3", "none", "open"),
        ("2", "none", "answered"),
        ("Skip it, but keep it for the overnight probe.", "keep", "open"),
    ],
    ids=["numeral-keep", "numeral-pass", "worded-keep"],
)
def test_hook_records_the_choice_from_the_reply(
    tmp_path: Path, reply: str, pick: str, status: str
) -> None:
    """A numeral needs no classifier; a worded reply goes through it; both settle the question."""
    paths, ledger, _, qid = _hooked(tmp_path)
    out = json.loads(Hooks(paths, Scripted(pick)).user_prompt(payload(reply)))
    assert "Checkpoint:" in out["hookSpecificOutput"]["additionalContext"]
    assert _question(ledger, qid)[0] == status
    assert ledger.count("question") == 1  # the reply was not matched as a new question


def test_hook_grades_an_answer_after_the_learner_chose_answer(tmp_path: Path) -> None:
    """After "1", the next reply is the answer: graded into evidence, not matched as a question."""
    paths, ledger, _, qid = _hooked(tmp_path)
    Hooks(paths, Scripted()).user_prompt(payload("1"))
    out = json.loads(Hooks(paths, Scripted()).user_prompt(payload("it rebinds the name")))
    assert "graded correct" in out["hookSpecificOutput"]["additionalContext"]
    assert _question(ledger, qid)[0] == "answered"
    assert ledger.count("knowledge_evidence WHERE kind = 'answered_student_q'") == 1


def test_hook_asks_for_a_number_when_the_reply_picks_nothing(tmp_path: Path) -> None:
    """An unrelated reply leaves the question waiting and tells the guide."""
    paths, ledger, _, qid = _hooked(tmp_path)
    out = json.loads(Hooks(paths, Scripted("none")).user_prompt(payload("what about generators?")))
    assert "ask once for 1" in out["hookSpecificOutput"]["additionalContext"]
    assert _question(ledger, qid)[0] == "pending"


# --- the Agent gate ---------------------------------------------------------------------------


def _gate(paths: Paths, subagent: str, session_id: str | None = None) -> dict[str, Any]:
    raw = {"session_id": session_id or AGENT,
           "tool_input": {"subagent_type": subagent}}  # fmt: skip
    out: dict[str, Any] = json.loads(Hooks(paths).agent_gate(json.dumps(raw)))
    decision: dict[str, Any] = out["hookSpecificOutput"]
    return decision


def _allowed(out: dict[str, Any]) -> bool:
    return bool(out["permissionDecision"] == "allow")


def test_gate_lets_only_the_picked_student_through(tmp_path: Path) -> None:
    """With curious picked, the skeptic is refused, curious passes, and other agents pass."""
    paths = Paths(tmp_path)
    ledger = Ledger(create_server(paths, classifier=Scripted()), paths)
    sid, (item, _) = _item(ledger)
    _checkpoint(ledger, sid, item)
    _attach(paths, sid)
    assert [_allowed(_gate(paths, s)) for s in ("curious", "skeptic", "Explore")] == [
        True,
        False,
        True,
    ]


def test_gate_refuses_a_student_when_no_checkpoint_is_open(tmp_path: Path) -> None:
    """Without an open checkpoint no student runs."""
    paths = Paths(tmp_path)
    paths.ensure_dirs()
    with Database(paths.db) as db:
        db.migrate()
    attach(paths)
    assert not _allowed(_gate(paths, "curious"))
    assert _allowed(_gate(paths, "curious", str(uuid4())))  # no deepdive session: not ours to gate
