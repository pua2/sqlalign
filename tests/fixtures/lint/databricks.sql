create table analytics.events (id bigint, created_at timestamp) using Delta partitioned by (created_at) tblproperties ('delta.appendOnly' = 'true');
create or replace table analytics.revenue using PARQUET as select a, Sum(b) as total from t group by all;
create table analytics.ice using Iceberg as select 1 as a;
create table if not exists analytics.t2 (a int) using delta;
