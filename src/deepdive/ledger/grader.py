"""Grade a user's answer to a student or recap question into knowledge evidence."""

from typing import Any
from uuid import UUID

from deepdive.classify import Choice, Classifier, ClassifierUnavailable
from deepdive.knowledge.update import record
from deepdive.ledger.context import LedgerContext
from deepdive.ledger.errors import InvalidInputError
from deepdive.store.enums import KnowledgeEvidenceGrade, KnowledgeEvidenceKind, QuestionAsker
from deepdive.store.models import Concept, Question, Rubric

GRADED_KINDS = {KnowledgeEvidenceKind.ANSWERED_STUDENT_Q, KnowledgeEvidenceKind.RECAP_CHECK}


class Grader:
    def __init__(self, ctx: LedgerContext, threshold: float, classifier: Classifier) -> None:
        self.ctx = ctx
        self.threshold = threshold
        self.classifier = classifier

    def grade(self, question_id: UUID, answer_text: str, session_id: UUID) -> dict[str, Any]:
        """Grade the answer against the rubric and store it, or return {"needs_judgement": true,
        rubric, guess} when the classifier is down or below the threshold."""
        question, rubric, concepts = self._check(question_id, session_id)
        state = (
            f"Question: {question.clean_text}\nKey points: {rubric.key_points}\n"
            f"Misconceptions: {rubric.misconceptions}\nUser's answer: {answer_text}"
        )
        grade = Choice(
            prompt="How well does the answer cover the key points?",
            options=[g.value for g in KnowledgeEvidenceGrade],
        )
        guess = None
        try:
            result = self.classifier.classify(state, {"grade": grade})
            guess = result.answers.get("grade")
        except ClassifierUnavailable:
            result = None
        if (
            result is None
            or result.needs_judgement
            or guess is None
            or guess.top[1] < self.threshold
        ):
            return {
                "needs_judgement": True,
                "rubric": rubric.model_dump(mode="json"),
                "guess": {"grade": guess.top[0], "confidence": guess.top[1]} if guess else None,
            }
        option, confidence = guess.top
        return self._store(
            question, concepts, session_id, KnowledgeEvidenceGrade(option), confidence,
            result.provider,
        )  # fmt: skip

    def set(
        self, question_id: UUID, grade: KnowledgeEvidenceGrade, confidence: float, session_id: UUID
    ) -> dict[str, Any]:
        """Store the guide's own grade."""
        question, _, concepts = self._check(question_id, session_id)
        return self._store(question, concepts, session_id, grade, confidence, "claude")

    def _check(self, question_id: UUID, session_id: UUID) -> tuple[Question, Rubric, list[Concept]]:
        store = self.ctx.store
        question = store.questions.require(question_id)
        session = store.sessions.require(session_id)
        if session.topic_id != question.topic_id:
            raise InvalidInputError("session_id must be a session of the question's topic")
        if not session.grading:
            raise InvalidInputError(
                "grading is off for this session; call session_grading_set to turn it on"
            )
        rubric = store.rubrics.get(question_id)
        if rubric is None:
            raise InvalidInputError("the question has no rubric: call rubric_write first")
        concepts = store.concepts.for_question(question_id)
        if not concepts:
            raise InvalidInputError("the question has no concepts: call concept_tag first")
        self._refuse_regrade(question_id, concepts)
        return question, rubric, concepts

    def _refuse_regrade(self, question_id: UUID, concepts: list[Concept]) -> None:
        # all concepts, not the first: tags added after a grade would hide it
        if any(
            e.question_id == question_id and e.kind in GRADED_KINDS
            for c in concepts
            for e in self.ctx.knowledge.list_evidence(c.id)
        ):
            raise InvalidInputError("the answer to this question is already graded")

    def _store(
        self,
        question: Question,
        concepts: list[Concept],
        session_id: UUID,
        grade: KnowledgeEvidenceGrade,
        confidence: float,
        grader: str,
    ) -> dict[str, Any]:
        at = self.ctx.now()
        kind = (
            KnowledgeEvidenceKind.RECAP_CHECK
            if question.asker == QuestionAsker.GUIDE
            else KnowledgeEvidenceKind.ANSWERED_STUDENT_Q
        )
        with self.ctx.store.db.transaction():
            self._refuse_regrade(question.id, concepts)
            for concept in concepts:
                record(
                    self.ctx.knowledge, concept.id, kind, at,
                    grade=grade, grader=grader, grader_confidence=confidence,
                    session_id=session_id, question_id=question.id,
                )  # fmt: skip
        return {
            "grade": grade,
            "confidence": confidence,
            "grader": grader,
            "evidence": len(concepts),
        }
