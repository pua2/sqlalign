-- #43: a postgres body with every loop, EXECUTE INTO and positional parameters
create or replace procedure a.p() language plpgsql as $$ declare n int; begin
for r in select a from t loop raise notice 'x'; end loop;
for i in array_lower($1,1)..array_upper($1,1) loop n := n + i; end loop;
while n > 1 loop n := n - 1; if n = 5 then exit; elsif n = 4 then continue; end if; end loop;
foreach z in array arr loop null; end loop;
execute 'select count(*) from t' into n;
end; $$;
