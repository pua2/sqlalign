-- #41: postgres statements 1.7 declined
SELECT o.order_id
FROM orders o
WHERE o.brand_name = :brand_name
  AND o.price      = ROUND(10.00, 2);

WITH c (a, b) AS (
  SELECT 1
       , 2
)

, d AS (
  SELECT 3
)

SELECT a
FROM c
   , d;

SELECT o.order_id
     , l.item_id
FROM orders o
   , LATERAL (SELECT i.item_id
              FROM items i
              WHERE i.order_id = o.order_id
              ORDER BY i.item_id
              LIMIT 1
             ) l;

INSERT INTO orders (
  SELECT order_id
  FROM orders_staging
);

INSERT INTO t
VALUES (1)
ON CONFLICT (k) DO UPDATE
SET v = 2
WHERE t.k = (SELECT 1);

DELETE FROM orders o
USING payments p, payment_statuses ps
WHERE p.order_id   = o.order_id
  AND ps.status_id = p.status_id;

MERGE INTO t
USING s
  ON t.id = s.id
WHEN MATCHED AND s.a <> t.a THEN UPDATE
  SET a = s.a
WHEN NOT MATCHED THEN INSERT
  (id)
  VALUES (s.id);

CREATE UNLOGGED TABLE t AS
SELECT a
FROM s;

CREATE TEMP TABLE tmp_orders
ON COMMIT DROP
AS
SELECT order_id
FROM orders;

CREATE TABLE app.calls (
    call_time TIME WITHOUT TIME ZONE
)
WITH (oids = FALSE);

CREATE TABLE s.t (
    processed_at TIMESTAMP WITHOUT TIME ZONE
)
TABLESPACE pg_default;

CREATE TABLE t (
    LIKE s.u
);
