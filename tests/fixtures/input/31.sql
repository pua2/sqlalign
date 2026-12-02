-- #31: snowflake // comments, $$ strings and DDL
create table if not exists events (id number(38, 0) not null, payload variant, note varchar(200) default $$n/a$$, created_at timestamp_ntz default current_timestamp());
select id, // the key
note, payload from events where created_at > dateadd(hour, -1, current_timestamp) and note rlike '^[a-z]+$';
update events set note = $$it's done$$ where id = 1; // one-off fix
delete from events where created_at < dateadd(day, -90, current_date);
