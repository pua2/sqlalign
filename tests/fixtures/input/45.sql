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
