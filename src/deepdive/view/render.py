"""`deepdive view`: one self-contained HTML file per topic (map, knowledge, latest digest).

Reads go through the `map_get` and `knowledge_view` ledger tools, `DigestBuilder`'s folder and
read-only store repos (parked questions, child topics); never SQL.
"""

import asyncio
import re
from html import escape
from pathlib import Path
from typing import Any

from deepdive.config import load_config
from deepdive.digest.build import DigestBuilder
from deepdive.ledger.context import LedgerContext
from deepdive.ledger.tools.knowledge import KnowledgeTools
from deepdive.ledger.tools.topics import TopicTools
from deepdive.store.models import Question, Topic

CSS = """
:root{--bg:#fff;--fg:#1d2229;--mut:#667;--line:#dde1e6;--card:#f6f7f9;--acc:#2b6cb0;--bad:#b83232}
@media(prefers-color-scheme:dark){:root{--bg:#14171c;--fg:#e4e7eb;--mut:#9aa3ad;--line:#2b3138;
--card:#1c2026;--acc:#6aa9e9;--bad:#f07070}}
body{margin:0 auto;max-width:56rem;padding:1rem;background:var(--bg);color:var(--fg);
font:16px/1.5 system-ui,sans-serif}
h1{margin:.2em 0}h2{margin-top:1.8em;border-bottom:1px solid var(--line)}a{color:var(--acc)}
section{overflow-x:auto}.mut{color:var(--mut)}.bad{color:var(--bad);font-weight:600}
table{border-collapse:collapse;width:100%}th,td{text-align:left;padding:.35rem .5rem;
border-bottom:1px solid var(--line)}
.bar{display:inline-block;width:6rem;height:.6rem;background:var(--card);
border:1px solid var(--line);vertical-align:middle}
.bar i{display:block;height:100%;background:var(--acc)}
.card{background:var(--card);padding:.5rem .8rem;margin:.5rem 0;border-radius:6px}
"""

_STATUS_ORDER = ("weakened", "open", "established")  # weakened first, then the rest by name


def _link(url: str | None) -> str:
    text = escape(url or "unknown source")
    if url and re.match(r"https?://", url, re.I):
        return f'<a href="{escape(url, quote=True)}" rel="noreferrer">{text}</a>'
    return text


def _items(items: list[str]) -> str:
    return "<ul>" + "".join(f"<li>{escape(i)}</li>" for i in items) + "</ul>" if items else ""


_LINK = re.compile(r"\[([^\]]+)\]\((https?://[^)\s]+)\)")


def _fmt(text: str) -> str:
    out = re.sub(r"`([^`]+)`", r"<code>\1</code>", escape(text))
    return re.sub(r"\*\*(.+?)\*\*", r"<strong>\1</strong>", out)


def _inline(text: str) -> str:
    """Links are cut out first, so bold and code never reach inside an href."""
    parts = _LINK.split(text)  # text, label, url, text, ...
    out = []
    for n in range(0, len(parts), 3):
        out.append(_fmt(parts[n]))
        if n + 2 < len(parts):
            href = escape(parts[n + 2], quote=True)
            out.append(f'<a href="{href}" rel="noreferrer">{escape(parts[n + 1])}</a>')
    return "".join(out)


def markdown(md: str) -> str:
    # shortcut: headings, "- " lists (indented continuation lines join the item), paragraphs,
    # links, bold, code only; no nesting or tables, upgrade when digests need more
    out: list[str] = []
    in_list = False
    for line in md.splitlines():
        close = "</li></ul>" if in_list else ""
        if m := re.match(r"(#{1,6})\s+(.*)", line):
            n = len(m[1])
            out.append(f"{close}<h{n}>{_inline(m[2])}</h{n}>")
            in_list = False
        elif line.startswith("- "):
            out.append(("</li>" if in_list else "<ul>") + f"<li>{_inline(line[2:])}")
            in_list = True
        elif in_list and line.startswith("  "):
            out[-1] += "<br>" + _inline(line.strip())
        elif line.strip():
            out.append(f"{close}<p>{_inline(line)}</p>")
            in_list = False
        elif in_list:
            out.append(close)
            in_list = False
    return "\n".join(out) + ("</li></ul>" if in_list else "")


class TopicNotFound(LookupError):
    pass


class TopicView:
    def __init__(self, ctx: LedgerContext) -> None:
        self.ctx = ctx
        self.topics = TopicTools(ctx)
        self.nodes = ctx.store.topics.list_all()
        self.digests = DigestBuilder(
            ctx.store,
            ctx.knowledge,
            load_config(ctx.paths.config).digest.folder(ctx.paths.digests),
        )

    def find(self, query: str) -> Topic:
        """A topic by id, exact title, or unique title prefix (any case); children included."""
        every = [t for n in self.nodes for t in (n, *n.children)]
        by_id = [t for t in every if str(t.id) == query.strip().lower()]
        if by_id:
            return by_id[0]
        q = query.casefold().strip()
        for hits in (
            [t for t in every if t.title.casefold() == q],
            [t for t in every if t.title.casefold().startswith(q)],
        ):
            if len(hits) == 1:
                return hits[0]
            if hits:
                names = ", ".join(f'"{t.title}"' for t in hits)
                raise TopicNotFound(f"ambiguous topic {query!r}: {names}; use the id")
        raise TopicNotFound(f"no topic matches {query!r}")

    def write(self, topic: Topic) -> Path:
        folder = self.ctx.paths.views
        folder.mkdir(parents=True, exist_ok=True)
        file = folder / f"{topic.id}.html"
        file.write_text(asyncio.run(self.render(topic)), "utf-8")
        return file

    async def render(self, topic: Topic) -> str:
        m = await self.topics.map_get(topic.id)
        parked = self.ctx.store.questions.list_parked(topic.id)
        concepts = (await KnowledgeTools(self.ctx).knowledge_view(topic.id))["concepts"]
        kids = next((n.children for n in self.nodes if n.id == topic.id), [])
        body = [
            f"<h1>{escape(topic.title)}</h1>",
            f'<p class="mut">{escape(topic.status)} · {topic.id}</p>',
            self._map(m, parked, kids),
            self._knowledge(concepts),
            self._digest(),
        ]
        return (
            '<!doctype html><html lang="en"><head><meta charset="utf-8">'
            '<meta name="viewport" content="width=device-width,initial-scale=1">'
            f"<title>{escape(topic.title)}</title><style>{CSS}</style></head><body>"
            + "".join(body)
            + "</body></html>"
        )

    def _map(self, m: dict[str, Any], parked: list[Question], kids: list[Topic]) -> str:
        out = ["<section><h2>Map</h2>"]
        if c := m["charter"]:
            out += [
                "<h3>Core questions</h3>", _items(c["core_questions"]),
                "<h3>In scope</h3>", _items(c["in_scope"]),
                f"<h3>Done when</h3><p>{escape(c['done_when'])}</p>",
            ]  # fmt: skip
        else:
            out.append('<p class="mut">No charter yet.</p>')
        done = sum(i["status"] == "done" for i in m["agenda"])
        out.append(f"<h3>Agenda ({done}/{len(m['agenda'])} done)</h3><ul>")
        for i in m["agenda"]:
            mark = "&#10003;" if i["status"] == "done" else "&#9675;"
            out.append(
                f"<li>{mark} {escape(i['facet'])} "
                f"<span class='mut'>{escape(i['status'])}</span></li>"
            )
        out.append("</ul><h3>Claims</h3>")
        rank = {s: n for n, s in enumerate(_STATUS_ORDER)}
        for c in sorted(m["claims"], key=lambda c: (rank.get(c["status"], 99), c["status"])):
            cls = "bad" if c["status"] == "weakened" else "mut"
            srcs = ", ".join(_link(s["url"]) for s in c["sources"]) or "no sources"
            out.append(
                f'<div class="card"><span class="{cls}">{escape(c["status"])}</span> '
                f"{escape(c['text'])}<br><small>{srcs}</small></div>"
            )
        out += ["<h3>Open questions</h3>", _items([q["text"] for q in m["open_questions"]])]
        out += ["<h3>Parked questions</h3>", _items([q.clean_text for q in parked])]
        if kids:
            out += ["<h3>Child topics</h3>", _items([k.title for k in kids])]
        return "".join(out) + "</section>"

    def _knowledge(self, concepts: list[dict[str, Any]]) -> str:
        rows = "".join(
            f"<tr><td>{escape(c['concept'])}</td>"
            f'<td><span class="bar"><i style="width:{c["level"] / 4 * 100:.0f}%"></i></span> '
            f"{c['level']:.1f}/4</td><td>{c['confidence']:.2f}</td>"
            f"<td>{escape((c['next_recap_at'] or '-')[:10])}</td></tr>"
            for c in sorted(concepts, key=lambda c: (c["level"], c["concept"]))
        )
        table = (
            "<table><tr><th>Concept</th><th>Level</th><th>Confidence</th><th>Next recap</th></tr>"
            f"{rows}</table>"
            if rows
            else '<p class="mut">No knowledge recorded yet.</p>'
        )
        return f"<section><h2>Knowledge</h2>{table}</section>"

    def _digest(self) -> str:
        days = sorted(self.digests.folder.glob("*.md"))
        if not days:
            return '<section><h2>Latest digest</h2><p class="mut">No digest yet.</p></section>'
        head = f"Latest digest · {escape(days[-1].stem)} (all topics)"
        return f"<section><h2>{head}</h2>{markdown(days[-1].read_text('utf-8'))}</section>"
