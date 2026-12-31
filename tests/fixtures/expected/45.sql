-- #45: a postgres body with a CASE statement, labels, queries in statements and long conditions
CREATE OR REPLACE PROCEDURE a.p(n INT)
LANGUAGE plpgsql
AS $$
DECLARE
  x INT;
  y INT;
  r RECORD;
BEGIN
  <<outer>>
  FOR r IN
    SELECT a
         , b
    FROM t
    WHERE a > 1
      AND b < 2
  LOOP
    CASE r.a
      WHEN 1 THEN
        x := 1;
      WHEN 2, 3 THEN
        x := 2;
      ELSE
        NULL;
    END CASE;
    SELECT a
         , b INTO STRICT x, y
    FROM t
    WHERE a = r.a;
    RETURN QUERY
      SELECT a
      FROM t
      WHERE b = r.b;
    IF aaaaaaaaaaaaaaaaaaaa = 1
       AND bbbbbbbbbbbbbbbbbbbbbbb = 2
       AND cccccccccccccccccccccccc = 3
       AND dddddddddddddddddddd = 4 THEN
      x := 1;
    ELSIF x > 1 THEN
      x := 2;
    END IF;
    <<inner>>
    WHILE x > 1 LOOP
      x := x - 1;
      EXIT outer WHEN x = 5;
    END LOOP inner;
  END LOOP outer;
  <<blk>>
  BEGIN
    y := 1;
  EXCEPTION
    WHEN OTHERS THEN
      RAISE NOTICE 'x';
  END blk;
END;
$$;
