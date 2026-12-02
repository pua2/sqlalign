-- #30: snowflake analytics (QUALIFY, DATEADD, CURRENT_DATE(), CTAS, MERGE)
with events as (select user_id, event_ts::date as d, event_type from raw.app.events where event_ts >= dateadd(day, -30, current_date())), dau as (select d, count(distinct user_id) as users from events group by d) select d, users, avg(users) over (order by d rows between 6 preceding and current row) as users_7d from dau order by d limit 100;
select o.order_id, c.name, o.total from orders o left join customers c on c.id = o.customer_id where o.status in ('open', 'paid') and o.total > 100 qualify row_number() over (partition by c.id order by o.total desc) = 1;
create or replace table analytics.revenue as select date_trunc('month', created_at) as month, sum(total) as revenue from orders group by 1;
merge into dim_customer t using stg_customer s on t.id = s.id when matched then update set name = s.name, updated_at = current_timestamp when not matched then insert (id, name) values (s.id, s.name);
