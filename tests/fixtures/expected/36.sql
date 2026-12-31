-- #36: postgres comments between clauses, around set operations and CTEs, and inside expressions
SELECT a
FROM s

-- second half
UNION ALL

SELECT a
FROM r;

WITH src AS (
  SELECT a
  FROM s
  -- where a > 1
)

-- next
, b AS (
  SELECT a
  FROM src
) -- tail

SELECT a
FROM b;

DELETE FROM t
-- old rows
WHERE b = 2;

UPDATE t -- flagged rows
SET a = s.a
-- source
FROM s
WHERE t.id = s.id;

SELECT a
FROM t
-- cap it
ORDER BY a
LIMIT 10;

SELECT CAST('daily' AS VARCHAR(20))
-- done
;

SELECT order_id -- one
     , order_status /* two */ -- three
     , CASE WHEN paid_at IS NOT NULL THEN 1
       END                 AS paid -- from payments
     , (SELECT b.name
        FROM e b
        WHERE b.id = a.id) AS brand --noqa
FROM orders;

SELECT COALESCE(a, /* first */ b) AS z
     , c
FROM s
WHERE a IN (1, /* one */ 2)
  AND (b = 1 OR c = 2 -- lo
      );
