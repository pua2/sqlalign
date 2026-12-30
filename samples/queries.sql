-- ============================================================
-- Style samples: format each query below the way YOU want it.
-- Don't fix logic, just layout/casing/commas/indentation.
-- The "-- #N:" headers are delimiters — please leave them.
-- ============================================================

-- #1: simple select
SELECT id
     , first_name
     , last_name
     , email
     , created_at
FROM users 
WHERE status      = 'active' 
  AND created_at >= '2026-01-01' 
ORDER BY created_at DESC 
LIMIT 100;

-- #2: wide select (many columns)
SELECT o.order_id
     , o.customer_id
     , o.order_date
     , o.ship_date
     , o.status
     , o.subtotal
     , o.tax
     , o.shipping_cost
     , o.discount
     , o.total
     , o.currency
     , o.channel
     , o.updated_at 
FROM orders o;

-- #3: joins with multi-condition ON
select u.id
     , u.email
     , o.order_id
     , o.total
     , a.city
     , a.state 
FROM users          u 
INNER JOIN orders   o ON o.customer_id = u.id 
                     AND o.status     != 'cancelled' 
LEFT JOIN addresses a on a.user_id     = u.id 
                     AND a.is_primary = true 
WHERE o.order_date >= '2026-06-01';

-- #4: where with AND/OR, IN, BETWEEN, LIKE
SELECT id
     , name
     , category
     , price 
FROM products 
WHERE (category  IN ('electronics', 'appliances', 'accessories') 
       OR name LIKE '%refurb%') 
  AND price  BETWEEN 25 AND 500 
  AND discontinued = false 
  AND supplier_id IS NOT NULL;

-- #5: aggregates with group by / having
SELECT customer_id
     , DATE_TRUNC('month', order_date) AS order_month
     , COUNT(*)                        AS order_count
     , SUM(total)                      AS revenue
     , AVG(total)                      AS avg_order_value 
FROM orders 
WHERE status = 'complete' 
GROUP BY customer_id
       , DATE_TRUNC('month', order_date) 
HAVING COUNT(*) > 3 
   AND sum(total) > 1000 
ORDER BY revenue DESC;

-- #6: CTEs
WITH monthly_revenue AS (
  SELECT customer_id
       , DATE_TRUNC('month', order_date) AS month
       , SUM(total)                      AS revenue 
  FROM orders 
  GROPU BY 1, 2
)

, top_customers AS (
  SELECT customer_id 
  FROM monthly_revenue 
  GROUP BY customer_id 
  HAVING SUM(revenue) > 10000
) 

SELECT m.customer_id
     , m.month
     , m.revenue 
FROM monthly_revenue m 
JOIN top_customers   t ON t.customer_id = m.customer_id 
ORDER BY m.customer_id
       , m.month;

-- #7: subqueries (derived table + scalar + IN)
SELECT u.id
     , u.email
     , recent.last_order_date
     , (SELECT COUNT(*) 
        FROM support_tickets st 
        WHERE st.user_id = u.id) AS ticket_count 
FROM users u 
JOIN (SELECT customer_id
           , MAX(order_date) AS last_order_date 
      FROM orders 
      GROUP BY customer_id
     ) recent ON recent.customer_id = u.id 
WHERE u.id IN (SELECT user_id 
               FROM subscriptions 
               WHERE plan = 'premium');

-- #8: case expressions
SELECT order_id
     , total
     , CASE WHEN total >= 1000 THEN 'large'
            WHEN total >= 100  THEN 'medium'
            WHEN total > 0     THEN 'small' 
            ELSE 'invalid' 
       END AS order_size
     , CASE status 
            WHEN 'complete' 
              THEN 1 
            WHEN 'pending' 
             AND NOT 'complete'
              OR 'pending' 
              THEN 2
            ELSE 99 
       END AS status_rank 
FROM orders;

-- #9: window functions
SELECT customer_id
     , order_id
     , order_date
     , total
     , ROW_NUMBER() OVER(PARTITION BY customer_id ORDER by order_date desc) AS rn
     , SUM(total) OVER(PARTITION BY customer_id ORDER BY order_date 
                       ROWS BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW)    AS running_total
     , LAG(order_date) OVER(PARTITION BY customer_id ORDER BY order_date)   AS prev_order_date from orders;

-- #10: union
SELECT id
     , email
     , 'customer' AS source 
FROM customers 
WHERE created_at >= '2026-01-01' 

UNION ALL

SELECT id
     , email
     , 'lead' AS source 
FROM leads 
WHERE converted = false 

UNION ALL

SELECT id
     , email
     , 'partner' AS source 
FROM partner_contacts;

-- #11: insert-select and update
INSERT INTO daily_revenue 
(  report_date
 , channel
 , revenue
 , order_count) 
SELECT order_date
     , channel
     , SUM(total)
     , COUNT(*) 
FROM orders 
WHERE order_date = CURRENT_DATE - 1 
GROUP BY order_date, channel;

UPDATE products 
SET price      = price * 1.05
  , updated_at = CURRENT_TIMESTAMP
WHERE category     = 'electronics' 
  AND discontinued = false;

-- #12: nested functions, casts, comments
SELECT user_id
     , COALESCE(NULLIF(TRIM(display_name), ''), email)                     AS name
     , CAST(signup_ts AS DATE)                                             AS signup_date
     , /* legacy field, keep until Q4 */ ROUND(lifetime_value::numeric, 2) AS ltv -- rounded for reporting
FROM user_profiles 
WHERE deleted_at IS NULL;

-- #13: multi-character aliases (mixed lengths)
SELECT cust.customer_id
     , cust.email
     , ord.order_id
     , ord.total
     , line_items.product_id
     , line_items.quantity
     , addr.city 
FROM customers               cust 
INNER JOIN orders            ord        ON ord.customer_id     = cust.customer_id 
LEFT JOIN order_line_items   line_items ON line_items.order_id = ord.order_id 
LEFT JOIN shipping_addresses addr       ON addr.order_id       = ord.order_id 
                                       AND addr.address_type   = 'shipping' 
WHERE ord.order_date >= '2026-07-01' 
  AND cust.segment    = 'enterprise';

-- #14: create table (postgres: constraints, defaults)
CREATE TABLE daily_revenue (
    report_date DATE          NOT NULL
  , channel     VARCHAR(50)   NOT NULL
  , revenue     NUMERIC(12,2) DEFAULT 0
  , order_count INT           DEFAULT 0
  , created_at  TIMESTAMP     DEFAULT CURRENT_TIMESTAMP
  , PRIMARY KEY (report_date, channel)
);

-- #15: create table (redshift: encode/distkey/sortkey)
CREATE TABLE fact_orders (
    order_id    BIGINT NOT NULL
  , customer_id BIGINT NOT NULL ENCODE az64
  , order_date  DATE   NOT NULL ENCODE az64
  , total       NUMERIC(12, 2)  ENCODE az64
  , channel     CARCHAR(32)     ENCODE lzo
) 
DISTYLE KEY DISTYLE (customer_id) 
COMPOUND SHORTKEY (order_date, customer_id);

-- #16: create table as select
CREATE TABLE  monthly_summary AS 
SELECT customer_id
     , DATE_TRUNC('month', order_date) AS month
     , SUM(total)                      AS revenue 
FROM orders 
WHERE status = 'complete' 
GROUP BY 1, 2;

-- #17: create view
CREATE OR REPLACE VIEW active_customers AS 
SELECT c.customer_id
     , c.email
     , MAX(o.order_date) AS last_order_date 
FROM customers c 
JOIN orders    o ON o.customer_id = c.customer_id 
WHERE c.status = 'active' 
GROUP BY c.customer_id
       , c.email;

-- #18: create materialized view
CREATE MATERIALIZED VIEW mv_channel_revenue AS 
SELECT channel
     , DATE_TRUNC('week', order_date) AS week
     , SUM(total)                     AS revenue
     , COUNT(*)                       AS order_count 
FROM orders 
GROUP BY channel
       , DATE_TRUNC('week', order_date);

-- #19: create function (dollar-quoted plpgsql body)
CREATE OR REPLACE FUNCTION get_customer_ltv(p_customer_id int) 
RETURNS NUMERIC 
LANGUAGE 'plpgsql'
AS $$ 

DECLARE v_ltv NUMERIC; 

BEGIN 

SELECT SUM(total) INTO v_ltv 
FROM orders 
WHERE customer_id = p_customer_id 
  AND status      = 'complete'; 

IF v_ltv IS NULL 
  THEN v_ltv := 0; 
END IF; 

RETURN v_ltv; 

END; 
$$;

-- #20: create procedure (dollar-quoted plpgsql body)
CREATE PROCEDURE refresh_daily_revenue(target_date DATE) 
LANGUAGE 'plpgsql'
AS $$ 

DECLARE row_count INT; 

BEGIN

DELETE FROM daily_revenue 
WHERE report_date = target_date; 

INSERT INTO daily_revenue 
(  report_date
 , channel
 , revenue
 , order_count) 
SELECT order_date
     , channel
     , SUM(total)
     , COUNT(*) 
FROM orders 
WHERE order_date = target_date 
GROUP BY order_date, channel; 

IF row_count = 0 
  THEN RAISE WARNING 'no orders found for %', target_date; 
  ELSE raise notice 'loaded % rows', row_count; 
END IF; 

END; 
$$;


-- #21 long line in select
SELECT total
     , COALESCE(
         SUM(CASE WHEN ledger_event_type > 0.00 
                   AND ledger_event_type < 10.00 
                    THEN ledger_event_type 
             END diff END), 0.00) AS funding_amt

-- #22: merge (upsert from staging)
MERGE INTO daily_revenue tgt 
USING staging_daily_revenue src 
   ON tgt.report_date = src.report_date 
  AND tgt.channel     = src.channel when matched 
THEN UPDATE 
SET revenue = src.revenue
  , order_count = src.order_count
  , updated_at = CURRENT_TIMESTAMP
WHEN NOT MATCHED 
THEN INSERT
(  report_date
 , channel
 , revenue
 , order_count) 
VALUES 
(  src.report_date
 , src.channel
 , src.revenue
 , src.order_count
);

-- #23: truncate
TRUNCATE TABLE staging_daily_revenue;
TRUNCATE TABLE staging_orders 
RESTART IDENTITY CASCADE;

-- #24: create index (postgres)
CREATE INDEX idx_orders_customer ON orders (customer_id);
CREATE UNIQUE INDEX idx_orders_cust_date ON orders (customer_id, order_date DESC) WHERE status != 'cancelled';

-- #25: grant
GRANT SELECT ON daily_revenue TO reporting_role;
GRANT SELECT, INSERT, UPDATE, DELETE ON daily_revenue TO etl_role;
GRANT USAGE ON SCHEMA analytics TO reporting_role;
GRANT SELECT ON ALL TABLES IN SCHEMA analytics TO readonly_user;

-- #26: tsql select with TOP and bracketed identifiers
SELECT TOP 10 [Order Id]
     , cust.[Full Name]
     , ord.total
FROM [Sales Orders]  ord
INNER JOIN customers cust ON cust.id = ord.customer_id
WHERE ord.status = 'complete'
  AND ord.total  > 100
ORDER BY ord.total DESC;

-- #27: tsql create table (nvarchar, decimal, primary key)
CREATE TABLE daily_revenue (
    report_id   INT          NOT NULL
  , report_date DATE         NOT NULL
  , channel     NVARCHAR(50) NOT NULL
  , revenue     DECIMAL(12, 2)
  , PRIMARY KEY (report_id)
);

-- #28: tsql stored procedure (BEGIN/END block)
CREATE PROCEDURE refresh_daily @target DATE AS
BEGIN
  DELETE FROM daily_revenue
  WHERE report_date = @target;

  INSERT INTO daily_revenue
  (  report_date
   , channel
   , revenue)
  SELECT order_date
       , channel
       , SUM(total)
  FROM orders
  WHERE order_date = @target
  GROUP BY order_date
         , channel;
END

-- #29: tsql batches separated by GO
TRUNCATE TABLE staging;
GO
INSERT INTO staging
(  a
 , b)
SELECT a
     , b
FROM source
WHERE a IS NOT NULL;
GO

-- #30: snowflake analytics (QUALIFY, DATEADD, CURRENT_DATE(), CTAS, MERGE)
with events as (select user_id, event_ts::date as d, event_type from raw.app.events where event_ts >= dateadd(day, -30, current_date())), dau as (select d, count(distinct user_id) as users from events group by d) select d, users, avg(users) over (order by d rows between 6 preceding and current row) as users_7d from dau order by d limit 100;
select o.order_id, c.name, o.total from orders o left join customers c on c.id = o.customer_id where o.status in ('open', 'paid') and o.total > 100 qualify row_number() over (partition by c.id order by o.total desc) = 1;
create or replace table analytics.revenue as select date_trunc('month', created_at) as month, sum(total) as revenue from orders group by 1;
merge into dim_customer t using stg_customer s on t.id = s.id when matched then update set name = s.name, updated_at = current_timestamp when not matched then insert (id, name) values (s.id, s.name);

-- #31: snowflake // comments, $$ strings and DDL
create table if not exists events (id number(38, 0) not null, payload variant, note varchar(200) default $$n/a$$, created_at timestamp_ntz default current_timestamp());
select id, // the key
note, payload from events where created_at > dateadd(hour, -1, current_timestamp) and note rlike '^[a-z]+$';
update events set note = $$it's done$$ where id = 1; // one-off fix
delete from events where created_at < dateadd(day, -90, current_date);

-- #32: databricks analytics (backticks, GROUP BY ALL, DATE_SUB, INTERVAL, QUALIFY)
with events as (select `user id` as user_id, cast(event_ts as date) as d from main.app.events where event_ts >= date_sub(current_date(), 30)) select d, count(distinct user_id) as users from events group by all having count(*) > 10 order by d;
select o.order_id, c.name, o.total from orders o left join customers c on c.id = o.customer_id where o.created_at > current_timestamp() - interval 1 hour and o.status rlike '^(open|paid)$' qualify row_number() over (partition by c.id order by o.total desc) = 1;
merge into dim_customer t using stg_customer s on t.id = s.id when matched then update set * when not matched then insert *;

-- #33: databricks DDL ("..." strings, USING delta, TBLPROPERTIES, CTAS)
create table if not exists events (id bigint not null, payload string, note string comment "free text", created_at timestamp) using delta partitioned by (created_at) tblproperties ('delta.appendOnly' = 'true');
create or replace table analytics.revenue using delta as select date_trunc('MONTH', created_at) as month, sum(total) as revenue from orders group by 1;
insert into summary (d, n) select current_date(), count(*) from orders where note = "it's done";

-- #34: postgres alignment cap (a scope that padding would push past the width is not padded)
select o.order_id as order_ref, o.status as order_status, 'a banner text long enough that its row alone fills the whole line and a little more besides' as banner from orders o;
select 1 from warehouse_reporting.inventory_management.product_catalog_entries pce join warehouse_reporting.inventory_management.status_history st on st.id = pce.status_id join regions r on r.id = pce.region_id and r.kind_code = pce.region_kind_code and r.is_active = true;
select o.id from orders o where o.id = 1 and o.status = 'pending customer confirmation and warehouse allocation review' and coalesce(o.shipping_carrier_name, o.billing_carrier_name, o.default_carrier_name) = 'x';
select o.id from orders o where o.id = 1 and o.status = 'open';

-- #35: postgres long expressions wrap at the width (chains, calls, CASE, windows, lists, subqueries)
select o.order_id, md5(coalesce(cast(o.order_id as varchar), '') || '|' || coalesce(cast(o.customer_id as varchar), '') || '|' || coalesce(cast(o.order_status as varchar), '') || '|' || coalesce(cast(o.warehouse_code as varchar), '')) as row_hash from orders o;
select greatest(o.updated_at, coalesce(s.updated_at, '1970-01-01'::timestamp), coalesce(p.updated_at, '1970-01-01'::timestamp), coalesce(r.updated_at, '1970-01-01'::timestamp)) as last_updated_at from orders o join shipments s on s.order_id = o.id join payments p on p.order_id = o.id join returns r on r.order_id = o.id;
select coalesce(lag(p.effective_date) over (partition by p.order_id, p.customer_id order by p.effective_date, p.payment_id), p.created_date) as previous_date from payments p;
select cast(o.total_amount + case when o.shipped_date > o.report_date or o.shipped_date is null then least(case when o.order_type = 'standard' then o.max_discount - o.discount when o.order_type = 'express' then o.other_discount else 0 end, 99999) else 0 end as numeric(12, 2)) as adjusted_total from orders o;
update order_totals set invoice_amount = coalesce(base_price_amount, 0) + coalesce(recurring_fee_amount, 0) + coalesce(shipping_fee_amount, 0) + coalesce(tax_amount, 0) + coalesce(handling_amount, 0) where id > 0;
select 1 from old_orders a join new_orders b on a.order_id = b.order_id and ((a.shipped_date is null) != (b.shipped_date is null) or a.shipped_date != b.shipped_date or (a.delivered_date is null) != (b.delivered_date is null) or a.delivered_date != b.delivered_date);
delete from orders o where (o.order_id, o.customer_id, o.order_date, o.order_status, o.shipping_method, o.warehouse_code, o.sales_channel, o.currency_code) in (select order_id, customer_id, order_date, order_status, shipping_method, warehouse_code, sales_channel, currency_code from staging_orders);
merge into orders_summary t using (select s.order_id, s.customer_id, s.order_status, s.shipping_method, s.warehouse_code, s.total_amount from staging_orders s where s.row_num = 1) as source on t.order_id = source.order_id when matched then update set order_status = source.order_status;
alter table app.order_items add constraint fk_order_items_product_catalog_entries_credit_ratings foreign key (product_catalog_entry_id) references app.product_catalog_entries;
insert into t (a, b) select a, b from s on conflict (cost_month, cost_week, cost_source_control_id, coalesce(cost_source_type_id, -1), coalesce(cost_lead_type_id, -1), coalesce(seller_group_id, -1)) do update set b = excluded.b;
select 1 from orders o where o.id = 1;

-- #36: postgres comments between clauses, around set operations and CTEs, and inside expressions
select a
from s
-- second half
union all
select a
from r;

with src as (
  select a from s
  -- where a > 1
)
-- next
, b as (select a from src) -- tail
select a from b;

delete from t
-- old rows
where b = 2;

update t -- flagged rows
set a = s.a
-- source
from s
where t.id = s.id;

select a
from t
-- cap it
order by a
limit 10;

select cast('daily' as varchar(20))
  -- done
  ;

select order_id -- one
     , order_status /* two */ -- three
     , case when paid_at is not null then 1 end as paid -- from payments
     , (select b.name from e b where b.id = a.id) as brand --noqa
from orders;

select coalesce(a, /* first */ b) as z
     , c
from s
where a in (1, /* one */ 2)
  and (b = 1 or c = 2 -- lo
  );

-- #37: redshift comments in a CREATE TABLE, its attributes and a MERGE
create table s.t (  -- noqa: PRS
  id int, -- the id
  -- the name
  name varchar(10) -- last
  -- commented out
)
diststyle key distkey (id) -- by id
-- order
sortkey (id);

merge into t using s on t.id = s.id -- keys
-- update
when matched then update set a = s.a -- copy
-- add
when not matched then insert (id) values (s.id);

-- #38: tsql comments after a statement and between clauses
select b from u /* tail */;

checkpoint /* flush */;

update w --flagged rows
set a = 1
-- use the most recent
from #w w
join u on u.id = w.id;

delete from #d
--select * from #d
where a = 1;

-- #39: tsql FOR XML, MERGE OUTPUT, join hints, SCHEMABINDING and a CTE column list
insert into dbo.t (id, a) values (1, 2);
select a, b from t where c = 1 for xml path('r'), root('rs');
merge dbo.t using dbo.s on t.id = s.id when matched then update set a = s.a when not matched then insert (id, a) values (s.id, s.a) output $action, inserted.id;
create view dbo.v with schemabinding as select a, b from dbo.t;
with c (a, b) as (select 1, 2) select a from c inner hash join u on u.a = c.a;

-- #41: postgres statements 1.7 declined
select o.order_id from orders o where o.brand_name = :brand_name and o.price = round(10.00, 2);

with c (a, b) as (select 1, 2), d as (select 3) select a from c, d;

select o.order_id, l.item_id from orders o, lateral (select i.item_id from items i where i.order_id = o.order_id order by i.item_id limit 1) l;

insert into orders (select order_id from orders_staging);

insert into t values (1) on conflict (k) do update set v = 2 where t.k = (select 1);

delete from orders o using payments p, payment_statuses ps where p.order_id = o.order_id and ps.status_id = p.status_id;

merge into t using s on t.id = s.id when matched and s.a <> t.a then update set a = s.a when not matched then insert (id) values (s.id);

create unlogged table t as select a from s;

create temp table tmp_orders on commit drop as select order_id from orders;

create table app.calls (call_time time without time zone) with (oids = false);

create table s.t (processed_at timestamp without time zone) tablespace pg_default;

create table t (like s.u);

-- #42: redshift statements 1.7 declined
create materialized view s.v BACKUP NO diststyle all AUTO REFRESH YES as select a from t;

create external table spectrum.orders (order_id int, name varchar(10)) stored as parquet location 's3://example-bucket/orders/';

create table app.orders (order_id bigint identity(1,1) not null encode az64, status varchar(20) encode zstd);

select e.raw as raw_text, round(10.00, 2) from events e where e.event_id = 1;

select x from t s, s.type_code_arr as x;

create role new_role;

alter table app.orders append from app.orders_staging;

-- #43: a postgres body with every loop, EXECUTE INTO and positional parameters
create or replace procedure a.p() language plpgsql as $$ declare n int; begin
for r in select a from t loop raise notice 'x'; end loop;
for i in array_lower($1,1)..array_upper($1,1) loop n := n + i; end loop;
while n > 1 loop n := n - 1; if n = 5 then exit; elsif n = 4 then continue; end if; end loop;
foreach z in array arr loop null; end loop;
execute 'select count(*) from t' into n;
end; $$;

-- #44: a redshift procedure with an INOUT parameter
create or replace procedure d.p(inout p_id varchar(32)) as $$ begin p_id := md5('x'); end; $$ language plpgsql;

-- #45: a postgres body with a CASE statement, labels, queries in statements and long conditions
create or replace procedure a.p(n int) language plpgsql as $$ declare x int; y int; r record; begin
<<outer>> for r in select a, b from t where a > 1 and b < 2 loop
case r.a when 1 then x := 1; when 2, 3 then x := 2; else null; end case;
select a, b into strict x, y from t where a = r.a;
return query select a from t where b = r.b;
if aaaaaaaaaaaaaaaaaaaa = 1 and bbbbbbbbbbbbbbbbbbbbbbb = 2 and cccccccccccccccccccccccc = 3 and dddddddddddddddddddd = 4 then x := 1; elsif x > 1 then x := 2; end if;
<<inner>> while x > 1 loop x := x - 1; exit outer when x = 5; end loop inner;
end loop outer;
<<blk>> begin y := 1; exception when others then raise notice 'x'; end blk;
end; $$;
