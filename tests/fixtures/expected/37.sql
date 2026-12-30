-- #37: redshift comments in a CREATE TABLE, its attributes and a MERGE
CREATE TABLE s.t ( -- noqa: PRS
    id   INT -- the id
  -- the name
  , name VARCHAR(10) -- last
-- commented out
)
DISTSTYLE KEY DISTKEY (id) -- by id
-- order
SORTKEY (id);

MERGE INTO t
USING s
  ON t.id = s.id -- keys
-- update
WHEN MATCHED THEN UPDATE
  SET a = s.a -- copy
-- add
WHEN NOT MATCHED THEN INSERT
  (id)
  VALUES (s.id);
