-- 0018_checkpoint: a student checkpoint held by the engine (E-05). A row is open (no question
-- yet), waiting (question_id set, chosen_at NULL; choice 'answer' means the learner's answer is
-- still to come) or closed (chosen_at set; choice NULL when the question was a duplicate or not a
-- question). A waiting checkpoint's question is 'pending': neither the probe nor the parked list
-- sees it.
INSERT INTO question_status (value) VALUES ('pending');

CREATE TABLE checkpoint_student (value TEXT PRIMARY KEY);
INSERT INTO checkpoint_student (value) VALUES ('curious'), ('skeptic');

CREATE TABLE checkpoint_choice (value TEXT PRIMARY KEY);
INSERT INTO checkpoint_choice (value) VALUES ('answer'), ('pass'), ('keep'), ('drop');

CREATE TABLE checkpoint (
    id          UUID PRIMARY KEY CHECK (id GLOB '????????-????-????-????-????????????' AND id NOT GLOB '*[^0-9a-f-]*'),
    session_id  UUID NOT NULL REFERENCES session (id),
    student     TEXT NOT NULL REFERENCES checkpoint_student (value),
    question_id UUID REFERENCES question (id),
    choice      TEXT REFERENCES checkpoint_choice (value),
    opened_at   TIMESTAMP NOT NULL CHECK (opened_at IS strftime('%Y-%m-%dT%H:%M:%SZ', opened_at)),
    chosen_at   TIMESTAMP CHECK (chosen_at IS strftime('%Y-%m-%dT%H:%M:%SZ', chosen_at))
);

CREATE INDEX checkpoint_session_id ON checkpoint (session_id);
CREATE INDEX checkpoint_question_id ON checkpoint (question_id);
