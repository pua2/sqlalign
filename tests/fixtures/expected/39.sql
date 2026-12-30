-- #39: tsql FOR XML, MERGE OUTPUT, join hints, SCHEMABINDING and a CTE column list
INSERT INTO dbo.t (id, a)
VALUES (1, 2);

SELECT a
     , b
FROM t
WHERE c = 1
FOR XML PATH('r'), ROOT('rs');

MERGE dbo.t
USING dbo.s
  ON t.id = s.id
WHEN MATCHED THEN UPDATE
  SET a = s.a
WHEN NOT MATCHED THEN INSERT
  (id, a)
  VALUES (s.id, s.a)
OUTPUT $ACTION, INSERTED.id;

CREATE VIEW dbo.v
WITH SCHEMABINDING
AS
SELECT a
     , b
FROM dbo.t;

WITH c (a, b) AS (
  SELECT 1
       , 2
)

SELECT a
FROM c
INNER HASH JOIN u ON u.a = c.a;
