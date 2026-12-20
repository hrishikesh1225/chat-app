-- A small dataset whose names appear nowhere in the app, for test_own_dataset.py.
-- Text ids, and `took` is a length in seconds that nothing states.
CREATE TABLE crews (tag text PRIMARY KEY, called text NOT NULL);
CREATE TABLE pieces (ref text PRIMARY KEY, crew text NOT NULL REFERENCES crews, heading text NOT NULL, took integer NOT NULL);
CREATE TABLE folk (code text PRIMARY KEY, nick text NOT NULL);
CREATE TABLE spins (n integer PRIMARY KEY, who text NOT NULL REFERENCES folk, piece text NOT NULL REFERENCES pieces,
                    moment timestamptz NOT NULL);
INSERT INTO crews SELECT 'c' || i, 'Crew ' || i FROM generate_series(1, 8) i;
-- p1 to p8: 3 to 5 minutes, one per crew. p9 is by the same crew as p1. p10 was last played long ago.
INSERT INTO pieces VALUES
  ('p1', 'c1', 'Harbour', 240), ('p2', 'c2', 'Lantern', 270), ('p3', 'c3', 'Gravel', 255), ('p4', 'c4', 'Orchard', 225),
  ('p5', 'c5', 'Static', 260), ('p6', 'c6', 'Meridian', 280), ('p7', 'c7', 'Kettle', 220), ('p8', 'c8', 'Plume', 300),
  ('p9', 'c1', 'Harbour Again', 220), ('p10', 'c7', 'Old Kettle', 220);
INSERT INTO folk VALUES ('f1', 'mira_walks'), ('f2', 'someone_else');
INSERT INTO spins SELECT i, 'f1', 'p' || i, now() - interval '3 days' FROM generate_series(1, 9) i;
INSERT INTO spins VALUES (10, 'f1', 'p10', now() - interval '90 days'), (11, 'f2', 'p10', now() - interval '1 day');
