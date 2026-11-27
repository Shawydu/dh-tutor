-- 0017_agenda_item_concept: the concepts an agenda item teaches, chosen when the agenda is set;
-- agenda_done(known) rates them. Items from before this migration have none.
CREATE TABLE agenda_item_concept (
    agenda_item_id UUID NOT NULL REFERENCES agenda_item (id),
    concept_id     UUID NOT NULL REFERENCES concept (id),
    PRIMARY KEY (agenda_item_id, concept_id)
);

CREATE INDEX agenda_item_concept_concept_id ON agenda_item_concept (concept_id);
