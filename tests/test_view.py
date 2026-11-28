"""`deepdive view`: the static HTML page is rendered from engine reads."""

from datetime import UTC, datetime
from pathlib import Path

import pytest
from typer.testing import CliRunner

from deepdive.cli import app
from deepdive.knowledge.store import KnowledgeState, SqliteKnowledgeStore
from deepdive.paths import Paths
from deepdive.store.db import Database
from deepdive.store.enums import QuestionAsker
from deepdive.store.ids import new_id
from deepdive.store.repos import Store
from deepdive.view.render import markdown

runner = CliRunner()


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Paths:
    """An empty deepdive home with a migrated database."""
    monkeypatch.setenv("DEEPDIVE_HOME", str(tmp_path))
    paths = Paths(tmp_path)
    paths.ensure_dirs()
    with Database(paths.db) as db:
        db.migrate()
    return paths


def test_view_renders_map_knowledge_and_digest_and_escapes(home: Paths) -> None:
    """The page holds charter, agenda, cited claim, concept state and digest; titles are escaped."""
    at = datetime(2026, 1, 1, tzinfo=UTC)
    with Database(home.db) as db:
        store = Store(db)
        topic = store.topics.create("<script>alert(1)</script>")
        store.charters.write(
            topic.id,
            core_questions=["Why snapshots?"], in_scope=["catalogs"], parked=[],
            done_when="Explain a commit.",
        )  # fmt: skip
        store.agenda.replace_items(topic.id, [("The metadata tree", [])])
        good = store.sources.register(
            url="https://example.org/spec", kind="blog", tier=3, seen_at=at
        )
        bad = store.sources.register(url="javascript:alert(1)", kind="blog", tier=3, seen_at=at)
        store.claims.add(topic.id, "Commits swap a pointer.", [good.id, bad.id])
        question = store.questions.add(topic.id, QuestionAsker.USER, "raw", "What is OCC?")
        with db.transaction():
            store.concepts.tag_question(question.id, ["OCC"], at)
        concept_id = store.concepts.list_all(topic.id)[0].id
        SqliteKnowledgeStore(db).set_state(
            KnowledgeState(
                concept_id=concept_id,
                level=3,
                confidence=0.4,
                stability=0,
                last_evidence_at=None,
                next_recap_at=datetime(2026, 2, 3, 9, tzinfo=UTC),
            )  # fmt: skip
        )
    (home.digests / "2026-01-02.md").write_text(
        "# Digest\n\n## Topic\n\n- **weakens** claim: x\n  Source: [ex](https://example.org/a).\n"
    )

    result = runner.invoke(app, ["view", "<script>", "--no-open"])

    assert result.exit_code == 0, result.output
    html = Path(result.output.strip()).read_text()
    assert "<script>alert(1)</script>" not in html
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in html
    expected = [
        "Why snapshots?", "Explain a commit.", "The metadata tree", "Commits swap a pointer.",
        "OCC", "2026-02-03", "3.0/4", '<a href="https://example.org/spec"',
        '<a href="https://example.org/a"',
    ]  # fmt: skip
    for text in expected:
        assert text in html
    assert 'href="javascript' not in html


def test_view_unknown_or_ambiguous_topic_errors(home: Paths) -> None:
    """No match and an ambiguous prefix both exit 1 with a clear message."""
    with Database(home.db) as db:
        Store(db).topics.create("Iceberg tables")
        Store(db).topics.create("Iceberg catalogs")
    missing = runner.invoke(app, ["view", "nope", "--no-open"])
    assert missing.exit_code == 1
    assert "no topic matches" in missing.output
    ambiguous = runner.invoke(app, ["view", "iceberg", "--no-open"])
    assert ambiguous.exit_code == 1
    assert "ambiguous" in ambiguous.output
    assert runner.invoke(app, ["view", "iceberg t", "--no-open"]).exit_code == 0


def test_view_looks_up_by_id(home: Paths) -> None:
    """A known id renders; a well-formed id that is not in the database is a clean error."""
    with Database(home.db) as db:
        topic = Store(db).topics.create("Iceberg")
    assert runner.invoke(app, ["view", str(topic.id), "--no-open"]).exit_code == 0
    missing = runner.invoke(app, ["view", str(new_id()), "--no-open"])
    assert missing.exit_code == 1
    assert "no topic matches" in missing.output


@pytest.mark.parametrize(
    "md",
    ['[x](https://a"onmouseover=1)', "[<b>](https://e)", "[x](javascript:alert(1))",
     "[x](https://e/**a**`b`)"],
    ids=["quote", "tag-label", "js-href", "format-in-href"],
)  # fmt: skip
def test_markdown_links_cannot_inject(md: str) -> None:
    """Quotes, tags, non-http hrefs and bold or code inside a URL never become markup."""
    html = markdown(md)
    assert '"onmouseover' not in html
    assert "<b>" not in html
    assert 'href="javascript' not in html
    assert "<strong>" not in html.split('href="')[-1].split('"')[0]
    assert "<code>" not in html.split('href="')[-1].split('"')[0]
