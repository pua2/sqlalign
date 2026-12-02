-- #30: snowflake analytics (QUALIFY, DATEADD, CURRENT_DATE(), CTAS, MERGE)
WITH events AS (
  SELECT user_id
       , event_ts::DATE AS d
       , event_type
  FROM raw.app.events
  WHERE event_ts >= DATEADD(DAY, -30, CURRENT_DATE())
)

, dau AS (
  SELECT d
       , COUNT(DISTINCT user_id) AS users
  FROM events
  GROUP BY d
)

SELECT d
     , users
     , AVG(users) OVER (ORDER BY d ROWS BETWEEN 6 PRECEDING AND CURRENT ROW) AS users_7d
FROM dau
ORDER BY d
LIMIT 100;

SELECT o.order_id
     , c.name
     , o.total
FROM orders         o
LEFT JOIN customers c ON c.id = o.customer_id
WHERE o.status IN ('open', 'paid')
  AND o.total   > 100
QUALIFY ROW_NUMBER() OVER (PARTITION BY c.id ORDER BY o.total DESC) = 1;

CREATE OR REPLACE TABLE analytics.revenue AS
SELECT DATE_TRUNC('month', created_at) AS month
     , SUM(total)                      AS revenue
FROM orders
GROUP BY 1;

MERGE INTO dim_customer t
USING stg_customer s
  ON t.id = s.id
WHEN MATCHED
THEN UPDATE
SET name       = s.name
  , updated_at = CURRENT_TIMESTAMP
WHEN NOT MATCHED
THEN INSERT
(  id
 , name)
VALUES
(  s.id
 , s.name
);
