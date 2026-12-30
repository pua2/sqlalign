-- #42: redshift statements 1.7 declined
create materialized view s.v BACKUP NO diststyle all AUTO REFRESH YES as select a from t;

create external table spectrum.orders (order_id int, name varchar(10)) stored as parquet location 's3://example-bucket/orders/';

create table app.orders (order_id bigint identity(1,1) not null encode az64, status varchar(20) encode zstd);

select e.raw as raw_text, round(10.00, 2) from events e where e.event_id = 1;

select x from t s, s.type_code_arr as x;

create role new_role;

alter table app.orders append from app.orders_staging;
