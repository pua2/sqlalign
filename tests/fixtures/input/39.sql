-- #39: tsql FOR XML, MERGE OUTPUT, join hints, SCHEMABINDING and a CTE column list
insert into dbo.t (id, a) values (1, 2);
select a, b from t where c = 1 for xml path('r'), root('rs');
merge dbo.t using dbo.s on t.id = s.id when matched then update set a = s.a when not matched then insert (id, a) values (s.id, s.a) output $action, inserted.id;
create view dbo.v with schemabinding as select a, b from dbo.t;
with c (a, b) as (select 1, 2) select a from c inner hash join u on u.a = c.a;
