-- #44: a redshift procedure with an INOUT parameter
CREATE OR REPLACE PROCEDURE d.p(INOUT p_id VARCHAR(32))
AS $$

BEGIN

p_id := MD5('x');

END;
$$
LANGUAGE plpgsql;
