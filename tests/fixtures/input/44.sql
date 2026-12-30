-- #44: a redshift procedure with an INOUT parameter
create or replace procedure d.p(inout p_id varchar(32)) as $$ begin p_id := md5('x'); end; $$ language plpgsql;
