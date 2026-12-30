-- #42: redshift statements 1.7 declined
CREATE MATERIALIZED VIEW s.v
BACKUP NO
DISTSTYLE ALL
AUTO REFRESH YES
AS
SELECT a
FROM t;

CREATE EXTERNAL TABLE spectrum.orders (
    order_id INT
  , name     VARCHAR(10)
)
STORED AS PARQUET
LOCATION 's3://example-bucket/orders/';

CREATE TABLE app.orders (
    order_id BIGINT IDENTITY(1, 1) NOT NULL ENCODE AZ64
  , status   VARCHAR(20)                    ENCODE ZSTD
);

SELECT e.raw AS raw_text
     , ROUND(10.00, 2)
FROM events e
WHERE e.event_id = 1;

SELECT x
FROM t s
   , s.type_code_arr AS x;

CREATE ROLE new_role;

ALTER TABLE app.orders APPEND FROM app.orders_staging;
