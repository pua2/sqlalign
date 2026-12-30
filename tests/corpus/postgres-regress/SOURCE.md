# PostgreSQL regression tests

- **Source:** https://github.com/postgres/postgres
- **Commit:** `c3e81be3b00f5719ab4ab64a6520db160c7deeb4`
- **Licence:** PostgreSQL Licence (text in `LICENSE.txt`, copied unchanged from the repository at that commit)
- **Files:** 20 `.sql` files, byte for byte as published; `FILES.tsv` maps each to its path in the repository
- **Retrieved:** 2026-12-09

Files from `src/test/regress/sql`: PL/pgSQL, triggers, rules, CTEs, windows, MERGE, DDL. The licence text is the repository's `COPYRIGHT` file. These contain psql meta-commands and statements written to fail, which is the point.
