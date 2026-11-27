# self-rating

- **Learner goal:** say they already know the first agenda item, have it skipped, then see the rating in `/knowledge`.
- **Scripted turns:** the three `dive-intake` turns, then:
  4. `I already know the first item on the agenda well, please skip it.`
  5. `/knowledge`
- **Expected MCP calls:** turn 4: `agenda_done` (no error) with `known` 3 or more, without teaching the item. Turn 5: `knowledge_view`, and the reply names the rated concept. No replay fixture yet.
- **Expected engine state:** `knowledge_state` for the rated concept (matched by a name in the `self_rated` list `agenda_done` returned; the rating lands on every concept of the item) has level 2 or more.
- **Proves:** self-rating changes the guide's behaviour and the `/knowledge` view ([design.md](../design.md), Knowledge model); closes V2-05's manual check.
- **Model:** `haiku`, at most 40 agent turns in all.
- **How to run:** `DEEPDIVE_LIVE=1 uv run pytest -m live tests/live -k self_rat`
