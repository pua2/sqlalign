select row(1, 2), Row(a, b), a::my_type, b::My_Type, my_udf(c), My_Udf(d) from t where (a, b) = row(1, 2);
select cast(a as int), extract(year from d), coalesce(a, b), exists (select 1 from u), current_date, current_timestamp, interval '1 day', date '2020-01-01', ts at time zone 'utc' from t;
create table t (id serial primary key, a timestamp with time zone, b double precision, c my_domain, d varchar(10), e boolean default true, f text default null);
create or replace function get_customer_ltv(p_customer_id int) returns numeric language plpgsql as $$ begin return (select Sum(total) from orders where customer_id = p_customer_id); end $$;
select a, rank() over (partition by b order by c rows between unbounded preceding and current row) from t;
merge into t using s on t.a = s.a when matched then update set b = s.b when not matched then insert (a, b) values (s.a, s.b);
