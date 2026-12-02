-- #33: databricks DDL ("..." strings, USING delta, TBLPROPERTIES, CTAS)
CREATE TABLE IF NOT EXISTS events (
    id         BIGINT NOT NULL
  , payload    STRING
  , note       STRING COMMENT "free text"
  , created_at TIMESTAMP
)
USING delta
PARTITIONED BY (created_at)
TBLPROPERTIES ('delta.appendOnly'='true');

CREATE OR REPLACE TABLE analytics.revenue
USING delta
AS
SELECT DATE_TRUNC('MONTH', created_at) AS month
     , SUM(total)                      AS revenue
FROM orders
GROUP BY 1;

INSERT INTO summary
(  d
 , n)
SELECT CURRENT_DATE()
     , COUNT(*)
FROM orders
WHERE note = "it's done";
