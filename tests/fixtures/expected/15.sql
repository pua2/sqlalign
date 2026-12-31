-- #15: create table (redshift: encode/distkey/sortkey)
CREATE TABLE fact_orders (
    order_id    BIGINT NOT NULL
  , customer_id BIGINT NOT NULL ENCODE AZ64
  , order_date  DATE   NOT NULL ENCODE AZ64
  , total       NUMERIC(12, 2)  ENCODE AZ64
  , channel     VARCHAR(32)     ENCODE LZO
)
DISTSTYLE KEY DISTKEY (customer_id)
COMPOUND SORTKEY (order_date, customer_id);
