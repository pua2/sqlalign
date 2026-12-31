select a, Dateadd(day, 1, b) as c, my_udf(x) as d from t qualify row_number() over (partition by a order by b) = 1;
create table t as select a, b from u where c is not null;
merge into t using s on t.a = s.a when matched then update set t.b = s.b when not matched then insert (a, b) values (s.a, s.b);
