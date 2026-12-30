-- #35: postgres long expressions wrap at the width (chains, calls, CASE, windows, lists, subqueries)
SELECT o.order_id
     , MD5(COALESCE(CAST(o.order_id AS VARCHAR), '')
           || '|'
           || COALESCE(CAST(o.customer_id AS VARCHAR), '')
           || '|'
           || COALESCE(CAST(o.order_status AS VARCHAR), '')
           || '|'
           || COALESCE(CAST(o.warehouse_code AS VARCHAR), '')) AS row_hash
FROM orders o;

SELECT GREATEST(o.updated_at
              , COALESCE(s.updated_at, '1970-01-01'::TIMESTAMP)
              , COALESCE(p.updated_at, '1970-01-01'::TIMESTAMP)
              , COALESCE(r.updated_at, '1970-01-01'::TIMESTAMP)) AS last_updated_at
FROM orders    o
JOIN shipments s ON s.order_id = o.id
JOIN payments  p ON p.order_id = o.id
JOIN returns   r ON r.order_id = o.id;

SELECT COALESCE(
           LAG(p.effective_date) OVER (PARTITION BY p.order_id, p.customer_id
                                       ORDER BY p.effective_date, p.payment_id)
         , p.created_date
       ) AS previous_date
FROM payments p;

SELECT CAST(
           o.total_amount
           + CASE WHEN o.shipped_date > o.report_date OR o.shipped_date IS NULL
                  THEN LEAST(
                           CASE WHEN o.order_type = 'standard' THEN o.max_discount - o.discount
                                WHEN o.order_type = 'express' THEN o.other_discount
                                ELSE 0
                           END
                         , 99999
                       )
                  ELSE 0
             END AS NUMERIC(12, 2)
       ) AS adjusted_total
FROM orders o;

UPDATE order_totals
SET invoice_amount = COALESCE(base_price_amount, 0)
    + COALESCE(recurring_fee_amount, 0)
    + COALESCE(shipping_fee_amount, 0)
    + COALESCE(tax_amount, 0)
    + COALESCE(handling_amount, 0)
WHERE id > 0;

SELECT 1
FROM old_orders a
JOIN new_orders b ON a.order_id = b.order_id
                 AND ((a.shipped_date IS NULL) != (b.shipped_date IS NULL)
                      OR a.shipped_date != b.shipped_date
                      OR (a.delivered_date IS NULL) != (b.delivered_date IS NULL)
                      OR a.delivered_date != b.delivered_date);

DELETE FROM orders o
WHERE (o.order_id
     , o.customer_id
     , o.order_date
     , o.order_status
     , o.shipping_method
     , o.warehouse_code
     , o.sales_channel
     , o.currency_code) IN (
          SELECT order_id
               , customer_id
               , order_date
               , order_status
               , shipping_method
               , warehouse_code
               , sales_channel
               , currency_code
          FROM staging_orders
      );

MERGE INTO orders_summary t
USING (SELECT s.order_id
            , s.customer_id
            , s.order_status
            , s.shipping_method
            , s.warehouse_code
            , s.total_amount
       FROM staging_orders s
       WHERE s.row_num = 1
      ) AS source
  ON t.order_id = source.order_id
WHEN MATCHED THEN UPDATE
  SET order_status = source.order_status;

ALTER TABLE app.order_items
    ADD CONSTRAINT fk_order_items_product_catalog_entries_credit_ratings
        FOREIGN KEY (product_catalog_entry_id)
        REFERENCES app.product_catalog_entries;

INSERT INTO t (a, b)
SELECT a
     , b
FROM s
ON CONFLICT (cost_month
           , cost_week
           , cost_source_control_id
           , COALESCE(cost_source_type_id, -1)
           , COALESCE(cost_lead_type_id, -1)
           , COALESCE(seller_group_id, -1)) DO UPDATE
SET b = excluded.b;

SELECT 1
FROM orders o
WHERE o.id = 1;
