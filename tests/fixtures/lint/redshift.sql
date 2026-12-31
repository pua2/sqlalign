create table app.orders (order_id bigint identity(1, 1) not null encode az64, status varchar(20) encode Zstd, note varchar(200) encode LZO, kind varchar(8) encode bytedict, raw_col int encode raw) diststyle even sortkey (order_id);
create external table spectrum.events (id bigint, payload varchar(max)) stored as Parquet location 's3://example-bucket/events/';
select Coalesce(a, 0) as a, my_udf(b) as b from t where d is not null;
