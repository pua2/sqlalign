-- #38: tsql comments after a statement and between clauses
SELECT b
FROM u /* tail */;

CHECKPOINT /* flush */;

UPDATE w --flagged rows
SET a = 1
-- use the most recent
FROM #w w
JOIN u ON u.id = w.id;

DELETE FROM #d
--select * from #d
WHERE a = 1;
