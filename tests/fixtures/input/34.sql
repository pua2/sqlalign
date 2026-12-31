-- #34: postgres alignment cap (a scope that padding would push past the width is not padded)
select o.order_id as order_ref, o.status as order_status, 'a banner text long enough that its row alone fills the whole line and a little more besides' as banner from orders o;
select 1 from warehouse_reporting.inventory_management.product_catalog_entries pce join warehouse_reporting.inventory_management.status_history st on st.id = pce.status_id join regions r on r.id = pce.region_id and r.kind_code = pce.region_kind_code and r.is_active = true;
select o.id from orders o where o.id = 1 and o.status = 'pending customer confirmation and warehouse allocation review' and coalesce(o.shipping_carrier_name, o.billing_carrier_name, o.default_carrier_name) = 'x';
select o.id from orders o where o.id = 1 and o.status = 'open';
