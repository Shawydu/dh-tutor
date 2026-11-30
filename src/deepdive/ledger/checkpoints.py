"""The student checkpoint: the engine picks the student, holds the student's question and records
the learner's choice, so the guide only relays text (design: "Student checkpoints")."""

import re
from typing import Any
from uuid import UUID

from deepdive.classify import Choice, Classifier, ClassifierUnavailable
from deepdive.ledger.context import LedgerContext
from deepdive.ledger.errors import InvalidInputError
from deepdive.ledger.grader import Grader
from deepdive.matcher.matcher import Matcher, clean_text
from deepdive.store.enums import (
    CheckpointChoice,
    CheckpointStudent,
    QuestionAsker,
    QuestionStatus,
    SessionStudentMode,
)
from deepdive.store.models import Checkpoint

OPTIONS = (
    "1. Answer it myself",
    "2. Pass it to the guide to answer",
    "3. Skip it, but keep it for the overnight probe",
    "4. Drop it",
)
NUMBERS = {
    "1": CheckpointChoice.ANSWER,
    "2": CheckpointChoice.PASS,
    "3": CheckpointChoice.KEEP,
    "4": CheckpointChoice.DROP,
}
_NUMERAL = re.compile(r"\s*([1-4])\s*[.)]?\s*")
NONE = "none"
REPLY_PROMPT = (
    "A student asked the learner a question and offered four options: answer it, pass it to the "
    "guide, skip it but keep it for the overnight probe, or drop it. Which does the reply pick? "
    f"Use {NONE} when it picks none of them."
)


class Checkpoints:
    def __init__(
        self, ctx: LedgerContext, grader: Grader, matcher: Matcher, classifier: Classifier
    ) -> None:
        self.ctx = ctx
        self.grader = grader
        self.matcher = matcher
        self.classifier = classifier

    def open(self, session_id: UUID) -> dict[str, Any]:
        """Pick the student for the session's next checkpoint and open it; the open checkpoint
        is returned again until its question is asked."""
        store = self.ctx.store
        session = store.sessions.require(session_id)
        if session.student_mode == SessionStudentMode.OFF:
            raise InvalidInputError("student mode is off for this session: skip the checkpoint")
        with store.db.transaction():
            waiting = store.checkpoints.waiting(session_id)
            if waiting is not None and waiting.question_id is not None:
                raise InvalidInputError("a checkpoint is waiting for the learner's choice")
            if waiting is None:
                waiting = store.checkpoints.open(
                    session_id,
                    self._pick(session.topic_id, session.student_mode),
                    at=self.ctx.now(),
                )
        return self._view(waiting, f"Call the {waiting.student} subagent, then checkpoint_ask.")

    def ask(
        self,
        session_id: UUID,
        question: str,
        concepts: list[str],
        key_points: list[str],
        misconceptions: list[str],
    ) -> dict[str, Any]:
        """Hold the student's question as pending and return the exact text to put to the learner;
        a duplicate or non-question closes the checkpoint with nothing stored."""
        store = self.ctx.store
        checkpoint = store.checkpoints.waiting(session_id)
        if checkpoint is None or checkpoint.question_id is not None:
            raise InvalidInputError("no open checkpoint: call checkpoint_open first")
        topic_id = store.sessions.require(session_id).topic_id
        result = self.matcher.match(
            question, topic_id, QuestionAsker(checkpoint.student), session_id
        )
        if result.question_id is None:
            with store.db.transaction():
                store.checkpoints.close(checkpoint.id, None, at=self.ctx.now())
            say = {
                "duplicate": "The learner has seen this question already: say so and move on.",
                "not_a_question": "That was not a question: say so and move on.",
            }.get(result.kind, "The question could not be checked: move on.")
            return {**self._view(checkpoint, say), "kind": result.kind, "closed": True}
        with store.db.transaction():
            store.questions.set_status(result.question_id, QuestionStatus.PENDING)
            store.concepts.tag_question(result.question_id, concepts, self.ctx.now())
            store.rubrics.write(result.question_id, key_points, misconceptions)
            checkpoint = store.checkpoints.attach_question(checkpoint.id, result.question_id)
        text = f"The {checkpoint.student} student asks: {clean_text(question)}\n\n" + "\n".join(
            OPTIONS
        )
        return {**self._view(checkpoint, "Show this text verbatim and wait."), "text": text}

    def choose(
        self, session_id: UUID, choice: CheckpointChoice, answer_text: str | None = None
    ) -> dict[str, Any]:
        """Record the learner's pick; `answer` with the answer text also grades it."""
        store = self.ctx.store
        checkpoint = store.checkpoints.waiting(session_id)
        if checkpoint is None or checkpoint.question_id is None:
            raise InvalidInputError("no checkpoint is waiting for a choice")
        qid, at = checkpoint.question_id, self.ctx.now()
        if choice == CheckpointChoice.ANSWER and answer_text is None:
            checkpoint = store.checkpoints.set_choice(checkpoint.id, choice)
            return self._view(checkpoint, "Ask the learner for their answer and wait.")
        graded: dict[str, Any] | None = None
        with store.db.transaction():
            if choice == CheckpointChoice.DROP:
                checkpoint = store.checkpoints.drop(checkpoint, at=at)
            else:
                status = (
                    QuestionStatus.OPEN
                    if choice == CheckpointChoice.KEEP
                    else QuestionStatus.ANSWERED
                )
                store.questions.set_status(qid, status)
                checkpoint = store.checkpoints.close(checkpoint.id, choice, at=at)
        if choice == CheckpointChoice.ANSWER:
            assert answer_text is not None
            if store.sessions.require(session_id).grading:
                graded = self.grader.grade(qid, answer_text, session_id)
        return {**self._view(checkpoint, self._after(choice, graded)), "graded": graded}

    def abandon(self, session_id: UUID) -> None:
        """The session ends with a checkpoint unfinished: it counts as dropped."""
        store = self.ctx.store
        with store.db.transaction():
            if checkpoint := store.checkpoints.waiting(session_id):
                store.checkpoints.drop(checkpoint, at=self.ctx.now())

    def read_reply(self, session_id: UUID, text: str) -> tuple[str, bool] | None:
        """The learner's reply while a checkpoint question waits: (note for the guide, whether the
        reply was a choice or an answer). None when no checkpoint question waits."""
        checkpoint = self.ctx.store.checkpoints.waiting(session_id)
        if checkpoint is None or checkpoint.question_id is None:
            return None
        picked = self._read(checkpoint, text)
        if picked is None:
            note = (
                "A student's question still waits for the learner. If this reply does not pick an "
                "option, ask once for 1 (answer), 2 (pass), 3 (keep for the probe) or 4 (drop)."
            )
            return note, False
        choice, answer = picked
        done = self.choose(session_id, choice, answer)
        return f"Checkpoint: {done['text']}", True

    def _read(
        self, checkpoint: Checkpoint, text: str
    ) -> tuple[CheckpointChoice, str | None] | None:
        if match := _NUMERAL.fullmatch(text):
            return NUMBERS[match.group(1)], None
        if checkpoint.choice == CheckpointChoice.ANSWER:  # the learner already chose to answer
            return CheckpointChoice.ANSWER, text
        try:
            result = self.classifier.classify(
                f"Reply: {text}",
                {
                    "pick": Choice(
                        prompt=REPLY_PROMPT, options=[c.value for c in CheckpointChoice] + [NONE]
                    )
                },
            )
        except ClassifierUnavailable:
            return None
        answer = result.answers.get("pick")
        if result.needs_judgement or answer is None:
            return None
        option, confidence = answer.top
        if option == NONE or confidence < self.grader.threshold:
            return None
        picked = CheckpointChoice(option)
        return picked, text if picked == CheckpointChoice.ANSWER else None

    def _pick(self, topic_id: UUID, mode: SessionStudentMode) -> CheckpointStudent:
        if mode != SessionStudentMode.BOTH:
            return CheckpointStudent(mode.value)
        last = self.ctx.store.checkpoints.last_student(topic_id)
        return (
            CheckpointStudent.SKEPTIC
            if last == CheckpointStudent.CURIOUS
            else CheckpointStudent.CURIOUS
        )

    def _view(self, checkpoint: Checkpoint, say: str) -> dict[str, Any]:
        return {
            "student": checkpoint.student,
            "question_id": checkpoint.question_id,
            "choice": checkpoint.choice,
            "text": say,
        }

    @staticmethod
    def _after(choice: CheckpointChoice, graded: dict[str, Any] | None) -> str:
        if choice == CheckpointChoice.DROP:
            return "The learner dropped the question; nothing was stored. Move on."
        if choice == CheckpointChoice.KEEP:
            return "Kept open for the overnight probe. Move on; do not park it."
        if choice == CheckpointChoice.PASS:
            return "The learner passed it to you: answer it, then move on."
        if graded is None:
            return "The learner answered (grading off). Build on it; correct misconceptions."
        if graded.get("needs_judgement"):
            return (
                "The learner answered. Grade it against the rubric yourself with answer_grade_set "
                "(with the question_id), then build on their answer."
            )
        return (
            f"The learner answered; graded {graded['grade']}. Build on it; correct misconceptions."
        )
