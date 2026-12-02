-- #31: snowflake // comments, $$ strings and DDL
CREATE TABLE IF NOT EXISTS events (
    id         NUMBER(38, 0) NOT NULL
  , payload    VARIANT
  , note       VARCHAR(200)  DEFAULT $$n/a$$
  , created_at TIMESTAMP_NTZ DEFAULT CURRENT_TIMESTAMP()
);

SELECT id // the key
     , note
     , payload
FROM events
WHERE created_at > DATEADD(HOUR, -1, CURRENT_TIMESTAMP)
  AND note   RLIKE '^[a-z]+$';

UPDATE events
SET note = $$it's done$$
WHERE id = 1; // one-off fix

DELETE FROM events
WHERE created_at < DATEADD(DAY, -90, CURRENT_DATE);
