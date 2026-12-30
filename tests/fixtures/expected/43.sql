-- #43: a postgres body with every loop, EXECUTE INTO and positional parameters
CREATE OR REPLACE PROCEDURE a.p()
LANGUAGE plpgsql
AS $$
DECLARE
  n INT;
BEGIN
  FOR r IN
    SELECT a
    FROM t
  LOOP
    RAISE NOTICE 'x';
  END LOOP;
  FOR i IN ARRAY_LOWER($1,1)..array_upper($1,1) LOOP
    n := n + i;
  END LOOP;
  WHILE n > 1 LOOP
    n := n - 1;
    IF n = 5 THEN
      EXIT;
    ELSIF n = 4 THEN
      CONTINUE;
    END IF;
  END LOOP;
  FOREACH z IN ARRAY arr LOOP
    NULL;
  END LOOP;
  EXECUTE 'select count(*) from t' INTO n;
END;
$$;
