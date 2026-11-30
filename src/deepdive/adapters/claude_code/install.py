"""Generate the Claude Code runtime workspace (.mcp.json, settings, skills, CLAUDE.md).

Formats checked against the Claude Code docs and the installed CLI (2.1.311), November 2026:
  https://code.claude.com/docs/en/settings.md   permissions and hooks in .claude/settings.json
  https://code.claude.com/docs/en/skills.md     skill frontmatter: description, argument-hint,
                                                $ARGUMENTS
  https://code.claude.com/docs/en/mcp.md        .mcp.json stdio entry
"""

import json
import shlex
from importlib import resources
from pathlib import Path

MARKER = ".deepdive-generated"
REPO = Path(__file__).resolve().parents[4]  # shortcut: assumes a checkout, not a wheel install
LOCKED = ["Bash", "Edit", "Write", "Read", "Glob", "Grep", "NotebookEdit"]
WEB = ["WebSearch", "WebFetch"]  # the interactive workspace allows them only through the hook

PICK = (
    "$ARGUMENTS is a number `n` or a title. A number counts only when a topic list showing it is "
    "earlier in this conversation: take that list's topic. Numbers are positions and shift, so "
    "with no such list call `topic_overview`, show it and ask which. For a title call "
    "`topic_overview` with `query` = the title: one topic whose title equals it (any case) is the "
    "pick; otherwise show the matches numbered and ask which."
)
RESUME = (
    "If $ARGUMENTS ends with `--item <id>`, drop that part before picking and pass the id as "
    "`item` to `resume_brief`. Call `resume_brief` with its id, then `session_start`, then present "
    "the brief as the guide's 'Resuming' section says."
)

SKILLS = {
    "dive": (
        "Start a deep dive on a topic, or continue one",
        "<topic or number>",
        f"The topic is: $ARGUMENTS\n\n{PICK} If that picks an existing topic, continue it: "
        f"{RESUME} If titles only partly match, ask 'continue <title> or start a new topic?'. "
        "With no match, or if the user chooses new, follow the guide's intake: call "
        "`topic_create`, then `session_start`, then begin scoping.",
    ),
    "topics": (
        "List your topics, a page at a time",
        "[page]",
        "Call `topic_overview` with `page` = $ARGUMENTS (default 1) and show each topic on one "
        "line, led by its number `n`: title, status, charter version, agenda done/total, open and "
        "parked question counts, last session date and a pin marker. Indent child topics under "
        "their parent with their own `n`. Under the list show 'page X of Y' and: 'Pick a number "
        "to continue it' plus 'n' for the next page and 'p' for the previous one where they "
        "exist. When the user replies with a number, continue that topic: "
        f"{RESUME} On 'n' or 'p' call `topic_overview` for that page. Do not start teaching.",
    ),
    "resume": (
        "Resume a topic where you left off",
        "[topic or number]",
        f"Resume the topic: $ARGUMENTS\n\n{PICK} {RESUME}",
    ),
    "student": (
        "Choose which students ask questions at checkpoints",
        "curious|skeptic|both|off",
        "Call `session_student_mode_set` with the open session's id and `mode` = $ARGUMENTS "
        "(one of curious, skeptic, both, off; ask which if it is none of these, or if no "
        "session is open). Confirm the mode in one line.",
    ),
    "knowledge": (
        "Show what the system thinks you know, and correct it",
        "[topic]",
        "Call `knowledge_view` (with `topic_id` when $ARGUMENTS names a topic; find it with "
        "`topic_list`) and show a compact table: concept, level 0-4, confidence, next recap. "
        "When the user corrects a level, call `self_rate` with the concept name and the new level "
        "and show the result with `knowledge_view` called without a topic (a self-rated concept "
        "belongs to no topic, so a topic view hides it).",
    ),
    "digest": (
        "Show today's morning digest",
        "[YYYY-MM-DD]",
        "Call `digest_get` (with `date` = $ARGUMENTS when given) and show the markdown. On "
        "`not_found` say no digest was built for that day and that `deepdive digest build` makes "
        "one. Then offer to resume any item: each item's resume command is "
        "`/resume <topic> --item <discovery id>`.",
    ),
    "sumup": (
        "Sum up a topic as a retrospective",
        "[topic or number]",
        f"Sum up the topic: $ARGUMENTS\n\n{PICK} Call `topic_recap` with its id and write the "
        "retrospective as the guide's 'Summing up' section says.",
    ),
    "charter": (
        "Show a topic's charter and its versions",
        "[topic or number]",
        f"Show the charter of the topic: $ARGUMENTS\n\n{PICK} Call `charter_get` for the latest "
        "charter and show it with its version number. The version number is also the count of "
        "versions: call `charter_get` with an earlier `version` only if asked.",
    ),
    "parked": (
        "Show parked questions for a topic",
        "[topic]",
        "Call `parked_list` for the topic named: $ARGUMENTS (ask which if none is named) "
        "and list the parked questions. If $ARGUMENTS is a phrase rather than a topic, use "
        "`parked_search` with it instead.",
    ),
}


class InstallError(Exception):
    pass


STUDENTS = ("curious", "skeptic")


def _persona_parts(name: str) -> tuple[dict[str, str], str]:
    """A persona file's front matter (flat `key: value` lines) and body."""
    text = resources.files("deepdive.personas").joinpath(f"{name}.md").read_text("utf-8")
    _, head, body = text.split("---\n", 2)
    meta = dict(line.split(": ", 1) for line in head.splitlines())
    return meta, body.strip()


def _persona(name: str) -> str:
    """A persona file's body, without its front matter."""
    return _persona_parts(name)[1]


def _subagent(name: str) -> str:
    """The persona as a Claude Code subagent: tool names get the MCP prefix."""
    meta, body = _persona_parts(name)
    # shortcut: hand-built front matter; a newline in a field breaks it, use YAML if personas grow
    tools = ", ".join(f"mcp__deepdive__{t.strip()}" for t in meta["tools"].strip("[]").split(","))
    head = f"name: {meta['id']}\ndescription: {meta['description']}\ntools: {tools}"
    return f"---\n{head}\n---\n{_persona('_shared')}\n\n{body}\n"


def _json(data: object) -> str:
    return json.dumps(data, indent=2) + "\n"


class Workspace:
    """The Claude Code workspace at `root`, wired to the deepdive checkout at `repo`."""

    def __init__(self, root: Path, repo: Path = REPO) -> None:
        self.root = root
        self.repo = repo

    def render(self) -> dict[str, str]:
        """Every generated file, keyed by its path relative to the workspace."""
        files: dict[str, str] = {}
        run = ["uv", "run", "--project", str(self.repo), "deepdive"]  # the one deepdive everywhere
        server = {"command": "uv", "args": [*run[1:], "mcp", "serve"]}
        files[".mcp.json"] = _json({"mcpServers": {"deepdive": server}})

        def hook(sub: str, **extra: object) -> dict[str, object]:
            return {"type": "command", "command": shlex.join([*run, "hook", sub]), **extra}

        files[".claude/settings.json"] = _json(
            {
                "permissions": {"allow": ["mcp__deepdive__*"], "deny": LOCKED},
                "hooks": {
                    # Claude Code's limit sits above the hook's own 8 s cut-off
                    "UserPromptSubmit": [{"hooks": [hook("user-prompt", timeout=10)]}],
                    "PreToolUse": [
                        {"matcher": "|".join(WEB), "hooks": [hook("pre-tool")]},
                        {"matcher": "Agent", "hooks": [hook("agent-gate")]},
                    ],
                    # every session_start (also after /clear or /resume) links the Claude session
                    "PostToolUse": [
                        {"matcher": "mcp__deepdive__session_start", "hooks": [hook("post-tool")]}
                    ],
                    "SessionStart": [
                        {"matcher": "startup|resume|clear", "hooks": [hook("session-start")]}
                    ],
                },
            }
        )
        files["CLAUDE.md"] = f"{_persona('_shared')}\n\n{_persona('guide')}\n"
        for name in STUDENTS:
            files[f".claude/agents/{name}.md"] = _subagent(name)
        for name, (desc, hint, body) in SKILLS.items():
            hint_line = f"argument-hint: {hint}\n" if hint else ""
            files[f".claude/skills/{name}/SKILL.md"] = (
                f"---\ndescription: {desc}\n{hint_line}---\n{body}\n"
            )
        return files

    def install(self) -> list[str]:
        """Write the workspace; returns the files whose content changed. Refuses foreign files."""
        files = self.render()
        if not (self.root / MARKER).exists():
            clash = [rel for rel in files if (self.root / rel).exists()]
            if clash:
                raise InstallError(f"{self.root} has no {MARKER}; refusing to overwrite: {clash}")
        self.root.mkdir(parents=True, exist_ok=True)
        (self.root / MARKER).write_text(
            "Generated by `deepdive init`; edits are overwritten.\n", "utf-8"
        )
        changed = self.drift()
        for rel in changed:
            target = self.root / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(files[rel], "utf-8")
        return changed

    def drift(self) -> list[str]:
        """Generated files that are missing or differ from what init would write."""
        return [
            rel
            for rel, text in self.render().items()
            if not (self.root / rel).is_file() or (self.root / rel).read_text("utf-8") != text
        ]
