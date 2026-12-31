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
