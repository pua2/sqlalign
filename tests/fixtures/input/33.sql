-- #33: databricks DDL ("..." strings, USING delta, TBLPROPERTIES, CTAS)
create table if not exists events (id bigint not null, payload string, note string comment "free text", created_at timestamp) using delta partitioned by (created_at) tblproperties ('delta.appendOnly' = 'true');
create or replace table analytics.revenue using delta as select date_trunc('MONTH', created_at) as month, sum(total) as revenue from orders group by 1;
insert into summary (d, n) select current_date(), count(*) from orders where note = "it's done";
