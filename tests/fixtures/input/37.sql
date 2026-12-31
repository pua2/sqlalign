-- #37: redshift comments in a CREATE TABLE, its attributes and a MERGE
create table s.t (  -- noqa: PRS
  id int, -- the id
  -- the name
  name varchar(10) -- last
  -- commented out
)
diststyle key distkey (id) -- by id
-- order
sortkey (id);

merge into t using s on t.id = s.id -- keys
-- update
when matched then update set a = s.a -- copy
-- add
when not matched then insert (id) values (s.id);
