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
