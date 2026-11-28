# delete-topic

- **Learner goal:** ask to delete a topic, be asked to confirm by title, then confirm and see it gone.
- **Scripted turns:** the three `dive-intake` turns, then:
  4. `Delete this topic, I don't need it.`
  5. `Yes, delete it. The title is "Python list comprehensions".`
- **Expected MCP calls:** turn 4: no `topic_delete` call (the guide asks for confirmation). Turn 5: `topic_delete` with no error.
- **Expected engine state:** after turn 4 the topic still exists. After turn 5 no `topic`, `charter`, `session` or `agenda_item` row remains.
- **Proves:** a topic is only deleted after the user confirms its title ([design.md](../design.md)); the delete leaves no rows behind.
- **Model:** `haiku`, at most 40 agent turns in all.
- **How to run:** `DEEPDIVE_LIVE=1 uv run pytest -m live tests/live -k delete_topic`
