-- #32: databricks analytics (backticks, GROUP BY ALL, DATE_SUB, INTERVAL, QUALIFY)
WITH events AS (
  SELECT `user id`              AS user_id
       , CAST(event_ts AS DATE) AS d
  FROM main.app.events
  WHERE event_ts >= DATE_SUB(CURRENT_DATE(), 30)
)

SELECT d
     , COUNT(DISTINCT user_id) AS users
FROM events
GROUP BY ALL
HAVING COUNT(*) > 10
ORDER BY d;

SELECT o.order_id
     , c.name
     , o.total
FROM orders         o
LEFT JOIN customers c ON c.id = o.customer_id
WHERE o.created_at > CURRENT_TIMESTAMP() - INTERVAL 1 HOUR
  AND o.status RLIKE '^(open|paid)$'
QUALIFY ROW_NUMBER() OVER (PARTITION BY c.id ORDER BY o.total DESC) = 1;

MERGE INTO dim_customer t
USING stg_customer s
  ON t.id = s.id
WHEN MATCHED THEN UPDATE SET *
WHEN NOT MATCHED THEN INSERT *;
