from typing import Any

from deepdive.ledger.context import LedgerContext
from deepdive.ledger.errors import InvalidInputError
from deepdive.ledger.grader import Grader
from deepdive.ledger.limits import Confidence, Facets, Id, Items, Summary
from deepdive.ledger.tools._common import Tools
from deepdive.matcher.matcher import STUDENTS
from deepdive.store.enums import KnowledgeEvidenceGrade, QuestionAsker


class GradingTools(Tools):
    """A student or recap question's rubric, and the user's answer to it graded into knowledge
    evidence."""

    def __init__(self, ctx: LedgerContext, grader: Grader) -> None:
        super().__init__(ctx)
        self.grader = grader

    async def rubric_write(
        self, question_id: Id, key_points: Facets, misconceptions: Items
    ) -> dict[str, Any]:
        """Write the rubric of an accepted student question (asker curious or skeptic) or of your
        own recap question (asker guide): the key points a good answer covers and the
        misconceptions to watch for. Do it before putting the question to the user. A later call
        replaces it."""
        question = self.ctx.store.questions.require(question_id)
        if question.asker not in STUDENTS | {QuestionAsker.GUIDE}:
            raise InvalidInputError("only a student or guide question has a rubric")
        rubric = self.ctx.store.rubrics.write(question_id, key_points, misconceptions)
        return rubric.model_dump(mode="json")

    async def answer_grade(
        self, question_id: Id, answer_text: Summary, session_id: Id
    ) -> dict[str, Any]:
        """Grade the user's answer to a student or recap question against its rubric and store the
        grade as evidence on each of the question's concepts (a recap_check for a guide question).
        Needs a rubric and concept_tag first.

        Below the confidence threshold (or with the classifier down) nothing is stored: you get
        {"needs_judgement": true, rubric, guess}; grade it yourself with answer_grade_set.
        """
        return self.grader.grade(question_id, answer_text, session_id)

    async def answer_grade_set(
        self, question_id: Id, grade: KnowledgeEvidenceGrade, confidence: Confidence, session_id: Id
    ) -> dict[str, Any]:
        """Store your own grade for the user's answer (after answer_grade said needs_judgement)."""
        return self.grader.set(question_id, grade, confidence, session_id)
