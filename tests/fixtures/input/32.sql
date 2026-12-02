-- #32: databricks analytics (backticks, GROUP BY ALL, DATE_SUB, INTERVAL, QUALIFY)
with events as (select `user id` as user_id, cast(event_ts as date) as d from main.app.events where event_ts >= date_sub(current_date(), 30)) select d, count(distinct user_id) as users from events group by all having count(*) > 10 order by d;
select o.order_id, c.name, o.total from orders o left join customers c on c.id = o.customer_id where o.created_at > current_timestamp() - interval 1 hour and o.status rlike '^(open|paid)$' qualify row_number() over (partition by c.id order by o.total desc) = 1;
merge into dim_customer t using stg_customer s on t.id = s.id when matched then update set * when not matched then insert *;
