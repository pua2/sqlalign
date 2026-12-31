select a, b from dbo.t for xml Path('r'), Root('rs'), Elements, Type;
select a from dbo.t for json path, without_array_wrapper;
merge dbo.t as tgt using dbo.s as src on tgt.id = src.id when matched then update set tgt.a = src.a when not matched then insert (id, a) values (src.id, src.a) output $Action, Inserted.id, deleted.id;
update dbo.t set a = 1 output Inserted.a, Deleted.a into @log;
delete from dbo.t output Deleted.a into @log where b = 1;
delete t output deleted.id from dbo.t t join dbo.u u on u.id = t.id;
set @r = (select a from dbo.t for xml raw('db'), elements);
select row_number() over (order by a) as rn, rank() over (order by a) as rk, coalesce(a, 0) as c, nullif(a, 0) as d, left(a, 1) as e, cast(a as int) as f from dbo.t;
GO
select N'abc' as a, getdate() as b, dbo.FnThing(a) as c from dbo.t
go
create procedure dbo.p @a int, @b varchar(10) = null as begin select @a as a, Isnull(@b, 'x') as b end
GO
