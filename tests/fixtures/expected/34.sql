-- #34: postgres alignment cap (a scope that padding would push past the width is not padded)
SELECT o.order_id AS order_ref
     , o.status AS order_status
     , 'a banner text long enough that its row alone fills the whole line and a little more besides' AS banner
FROM orders o;

SELECT 1
FROM warehouse_reporting.inventory_management.product_catalog_entries pce
JOIN warehouse_reporting.inventory_management.status_history st ON st.id = pce.status_id
JOIN regions r ON r.id = pce.region_id
  AND r.kind_code = pce.region_kind_code
  AND r.is_active = TRUE;

SELECT o.id
FROM orders o
WHERE o.id = 1
  AND o.status = 'pending customer confirmation and warehouse allocation review'
  AND COALESCE(o.shipping_carrier_name, o.billing_carrier_name, o.default_carrier_name) = 'x';

SELECT o.id
FROM orders o
WHERE o.id     = 1
  AND o.status = 'open';
