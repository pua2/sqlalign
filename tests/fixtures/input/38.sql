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
