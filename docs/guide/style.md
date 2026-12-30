# The house style

Read this page to see exactly what sqlalign does to your SQL, construct by construct,
and to find the handful of decisions you can change.

Every SQL block below is real output from `sqlalign --stdout`, paired with the
messy input that produced it. A few later blocks reuse an input shown earlier.
Nothing here is hand-written "expected" SQL.

If you only want the summary: sqlalign stacks lists one item per line with the
separator leading, and pads repeated elements into vertical columns. It does not
change what your SQL means, and it does not lint.

## Two rules generate most of the layout

**One element per line, separator first.** In any stacked list: select items,
`GROUP BY` columns, `SET` assignments, `CREATE TABLE` columns, each item gets its
own line, opened by the comma rather than closed by it. In a clause, the first
item rides the clause keyword's line.

**Repeated elements pad into a column.** Table aliases, `AS` aliases, `ON`
keywords, comparison operators, `THEN` values, column types: each kind gets one
column per scope, wide enough for the longest entry. One cap, all or nothing:
a scope is not padded at all if padding would put any of its rows past the width
(`--width`, 100 by default), so one long entry cannot push a whole column out of
view.

Two details make the columns look the way they do:

- Everything except operators is **left-aligned** and starts one space past the
  longest content to its left.
- **Operators right-align.** Their *end* is what lines up, so `=`, `>=`, `IN`,
  `IS` and `BETWEEN` all finish in the same column and their right-hand operands
  start together.

A **scope** is the region a column spans: one select list, one whole `FROM`
block, one `WHERE` clause, one `CASE`. Brackets end a scope, so a subquery or CTE
aligns internally and never with its parent.

## The select list

```sql
select id, first_name, last_name, email, created_at from users where status = 'active' and created_at >= '2026-01-01' order by created_at desc limit 100;
```

```sql
SELECT id
     , first_name
     , last_name
     , email
     , created_at
FROM users
WHERE status      = 'active'
  AND created_at >= '2026-01-01'
ORDER BY created_at DESC
LIMIT 100;
```

The first item stays on the `SELECT` line. Every later item starts in that same
column, with its comma two columns to the left. `*` is never expanded into
columns.

When items carry aliases, the `AS` keywords form a column across the select list.
An alias keeps the form you wrote: `SELECT a x` stays `a x` and `a as x` becomes
`a AS x`. sqlalign never invents an alias where you had none, and never changes
the name you chose:

```sql
select customer_id, date_trunc('month', order_date) as order_month, count(*) as order_count, sum(total) as revenue, avg(total) as avg_order_value from orders where status = 'complete' group by customer_id, date_trunc('month', order_date) having count(*) > 3 and sum(total) > 1000 order by revenue desc;
```

```sql
SELECT customer_id
     , DATE_TRUNC('month', order_date) AS order_month
     , COUNT(*)                        AS order_count
     , SUM(total)                      AS revenue
     , AVG(total)                      AS avg_order_value
FROM orders
WHERE status = 'complete'
GROUP BY customer_id
       , DATE_TRUNC('month', order_date)
HAVING COUNT(*)   > 3
   AND SUM(total) > 1000
ORDER BY revenue DESC;
```

T-SQL also writes an alias first, `alias = expr`. That form is kept too, never
rewritten to `expr AS alias`, and the `=` signs form a column the way the `AS`
keywords do. A list can mix all three forms; each item keeps its own:

```sql
SELECT Total = a.Amount + a.Tax
     , Name  = RTRIM(a.First) + ' ' + RTRIM(a.Last)
     , a.Id
     , a.Status AS State
FROM dbo.Accounts a
```

A `CASE`, window or subquery value hangs from the value, not from the alias. A
string on the left (`'total' = x`, `N'total' = x`) is an alias like a name is, and
joins the `=` column. `@var = expr` is a variable assignment, not an alias, and a
qualified name on the left (`a.b = 1`) is a comparison, so neither does. A comment
inside such an item (between the alias and its value) is declined as `comment
buried in expression`, naming the comment's line. The `aliases` and `column_aliases` align targets cover the
`=` column.

### Long chains

An item that is a chain of one kind of operator (`AND`, `OR`, `+`, `-`, `*`, `/`,
`%` or `||`) and passes the width breaks before each operator, one operand to a
row. The operands share the item column and each operator hangs to the left of
them, ending under the leading comma, the way `AND` ends under `WHERE`. An alias
goes on the last row and joins the alias column from there, so one long item no
longer sets the column for the rest of the list:

```sql
select order_id, is_paid and is_shipped and is_not_returned and has_valid_address and has_valid_contact as is_complete, customer_first_name || ' ' || customer_middle_name || ' ' || customer_last_name || ' ' || customer_suffix as customer_name from orders;
```

```sql
SELECT order_id
     , is_paid
   AND is_shipped
   AND is_not_returned
   AND has_valid_address
   AND has_valid_contact AS is_complete
     , customer_first_name
    || ' '
    || customer_middle_name
    || ' '
    || customer_last_name
    || ' '
    || customer_suffix   AS customer_name
FROM orders;
```

An operand that is a `CASE` and passes the width takes the multi-line `CASE`
layout, and so does a call around a single `CASE`. A chain breaks at its own
precedence only: in `a * b + c * d` the break is at the `+`. With
`boolean_operator_position = "trailing"` the `AND` or `OR` ends each row and the
operands stay in their column. Where the select list's indent leaves no room to hang the operator
(`select_indent` under 6 for `AND`, under 5 for `||`, under 4 for the one-character
operators, as in the `dbt` and `gitlab` presets),
each operator leads its row at the item column, ahead of its operand. Left on one row: an item that carries a comment, and
a chain the generator spells differently from `operand operator operand` (a
dialect that rewrites `||` as `CONCAT`).

### GROUP BY, ORDER BY, LIMIT

`GROUP BY` and `ORDER BY` use the same stacking rule as the select list, with two
exceptions. A **single item stays inline**: `ORDER BY revenue DESC` above. So do
**positional references**, however many: `GROUP BY 1, 2` stays on one line (see the
CTE example further down). Two or more named columns stack. `LIMIT` gets its own
line.

### Set operations

A set operator sits alone on its line with a blank line on each side, and each
branch is formatted independently:

```sql
select id, email, 'customer' as source from customers where created_at >= '2026-01-01' union all select id, email, 'lead' as source from leads where converted = false union all select id, email, 'partner' as source from partner_contacts;
```

```sql
SELECT id
     , email
     , 'customer' AS source
FROM customers
WHERE created_at >= '2026-01-01'

UNION ALL

SELECT id
     , email
     , 'lead' AS source
FROM leads
WHERE converted = FALSE

UNION ALL

SELECT id
     , email
     , 'partner' AS source
FROM partner_contacts;
```

A trailing `ORDER BY`, `LIMIT` or `OFFSET` belongs to the whole operation, so it
follows the last branch at the statement's column with no blank line before it.
A branch in parentheses keeps its own `ORDER BY` or `LIMIT` inside them:

```sql
select id from customers union all select id from leads order by 1 limit 10;
```

```sql
SELECT id
FROM customers

UNION ALL

SELECT id
FROM leads
ORDER BY 1
LIMIT 10;
```

## The FROM block

Table aliases align into one column that spans the whole `FROM` block: the base
table and every join together, not each join on its own. Table aliases render
implicitly, so `FROM orders AS o` comes back as `FROM orders o`.

```sql
select cust.customer_id, cust.email, ord.order_id, ord.total, line_items.product_id, line_items.quantity, addr.city from customers cust inner join orders ord on ord.customer_id = cust.customer_id left join order_line_items line_items on line_items.order_id = ord.order_id left join shipping_addresses addr on addr.order_id = ord.order_id and addr.address_type = 'shipping' where ord.order_date >= '2026-07-01' and cust.segment = 'enterprise';
```

```sql
SELECT cust.customer_id
     , cust.email
     , ord.order_id
     , ord.total
     , line_items.product_id
     , line_items.quantity
     , addr.city
FROM customers               cust
INNER JOIN orders            ord        ON ord.customer_id     = cust.customer_id
LEFT JOIN order_line_items   line_items ON line_items.order_id = ord.order_id
LEFT JOIN shipping_addresses addr       ON addr.order_id       = ord.order_id
                                       AND addr.address_type   = 'shipping'
WHERE ord.order_date >= '2026-07-01'
  AND cust.segment    = 'enterprise';
```

`shipping_addresses` is the longest table name, so the alias column opens one
space past it and `cust`, `ord`, `line_items` and `addr` all start there.

## The ON/AND condition column

This is the part of the style you are least likely to have seen before. Look at
the same block again:

```sql
FROM customers               cust
INNER JOIN orders            ord        ON ord.customer_id     = cust.customer_id
LEFT JOIN order_line_items   line_items ON line_items.order_id = ord.order_id
LEFT JOIN shipping_addresses addr       ON addr.order_id       = ord.order_id
                                       AND addr.address_type   = 'shipping'
```

Three columns run the full height of the block: the aliases, the `ON` keyword, and
the `=` operators. The join conditions therefore read as a two-column table of left
operand and right operand, across every join at once and not per join. (Table names
are not a column; they start wherever their join keyword ends.)

An extra condition drops to its own line and its `AND` right-aligns to end where
`ON` ends, so `ON` and `AND` read as one stack of connectives.

Aligning aliases is not unusual: sqlfluff aligns alias expressions too. Carrying
one `ON`/`AND` column across an entire `FROM` block is the unusual part: the other
formatters surveyed in the README break the line instead of padding it. If you
want it gone, `--align-targets` drops `join_conditions` and keeps the rest.

## WHERE and HAVING

The first condition rides the keyword's line. Later conditions get their own
lines, and their `AND`/`OR` right-aligns to **end where the keyword ends**:
column 5 for `WHERE`, column 6 for `HAVING`. That is why `AND` is indented two
under `WHERE` and three under `HAVING`.

Within the clause, comparison operators right-align:

```sql
SELECT id, name, category, price FROM products WHERE (category IN ('electronics', 'appliances', 'accessories') OR name LIKE '%refurb%') AND price BETWEEN 25 AND 500 AND discontinued = false AND supplier_id IS NOT NULL;
```

```sql
SELECT id
     , name
     , category
     , price
FROM products
WHERE (category  IN ('electronics', 'appliances', 'accessories')
       OR name LIKE '%refurb%')
  AND price  BETWEEN 25 AND 500
  AND discontinued = FALSE
  AND supplier_id IS NOT NULL;
```

Two things are worth reading closely there.

**Operators end together, they do not start together.** `BETWEEN`, `=` and `IS`
are 7, 1 and 2 characters wide, and all three finish in the same column, so the
values to their right line up.

**A parenthesized group is its own sub-scope.** `IN` and `LIKE` align with each
other inside the parens; `BETWEEN`, `=` and `IS` align with each other outside it.
The two groups do not share a column. Inside the group, `OR` aligns with the
group's first condition rather than with the outer `AND`.

A condition that passes the width and is one of these two shapes is broken
instead of left on one row. An `IN (...)` list stacks one value per line, the way an
`INSERT` column list does, hanging from the condition and not from the operator
column. A scalar subquery to the right of `=`, `!=`, `>`, `>=`, `<` or `<=` is
laid out like any other query, one column past its `(`; its operator stays where
it falls, outside the operator column, so the body cannot be detached from its
paren:

```sql
select id from orders where status in ('pending', 'processing', 'shipped', 'delivered', 'returned', 'cancelled', 'refunded', 'on_hold') and total > (select avg(total) from orders o2 where o2.region = orders.region and o2.status = 'delivered' and o2.year = 2026);
```

```sql
SELECT id
FROM orders
WHERE status IN (
          'pending'
        , 'processing'
        , 'shipped'
        , 'delivered'
        , 'returned'
        , 'cancelled'
        , 'refunded'
        , 'on_hold'
      )
  AND total > (SELECT AVG(total)
               FROM orders o2
               WHERE o2.region = orders.region
                 AND o2.status = 'delivered'
                 AND o2.year   = 2026);
```

In a JOIN's `ON`, a subquery or an `IN (...)` list that passes the width is laid out as in
a `WHERE`, whatever column the aligned `ON` puts the condition in: the subquery opens on the
condition's row and its body starts under the first word after the `(`; a list stacks one value
per row, four columns in from the condition, with the `)` under it.

```sql
JOIN a.c       c  ON lo.id = c.lo_id
                 AND lo.status_id IN (SELECT id
                                      FROM a.statuses
                                      WHERE name IN ('accepted'))
```

At narrow widths it falls back as a `WHERE`'s does: when the body or the stacked list hung
from the condition would still pass the width, it is laid out from the join row instead, as it
was before: the `)` at the join row's item column and the body (or the list, one value per row)
four columns in from it. For the joins of a table, the row that ends with the `)` counts what
follows it, a trailing `AND`/`OR` and any comments, when the layout is chosen, and a join row that drops its `ON` to a row of its own is
measured where it prints, with the `ON` moved. The `ON` of a derived table or a `LATERAL` is
laid out for the column its condition has before alignment. These are estimates, so the layout
is never wider than the one it replaces: when a statement's layout prints a row past the width
and wider than the same statement laid out from the join row, as it was before conditions
hung, the statement keeps that layout.

A subquery the layout declines keeps its one line. `IN (SELECT ...)` and `EXISTS (...)` in a
`WHERE` are unchanged. An `IN (...)` list in a select item stacks the same way,
hanging from the item column.

A negation keeps the side of the operand it was written on, in every dialect:
`NOT x IS NULL`, `NOT x IN (...)`, `NOT x BETWEEN ...`, `NOT x LIKE ...`, `NOT x
ILIKE ...` and `NOT x SIMILAR TO ...` stay as they are, and so do `x IS NOT NULL`,
`x NOT IN (...)` and the rest. The operator still takes its column.

`EXPLAIN [ANALYZE] [VERBOSE] SELECT ...` lays out its query as a statement of its own,
on a line under the `EXPLAIN` words, and cases the words before it; a parenthesised option list (`(analyze, buffers)`) is
kept as written. `--explain-placement inline` starts the query on the `EXPLAIN` row
instead, with the rest of it indented to match and laid out in the width that is left
(see [explain_placement](#explain-placement-the-query-after-explain)); a T-SQL file has
no such form.

## CASE

sqlalign has two `CASE` forms and picks between them automatically.

**Short form** puts each `WHEN cond THEN val` on one line, with the `WHEN`s
aligned one space past `CASE` and the `THEN`s padded into a column. `END` sits
under `CASE`.

**Long form** puts `THEN` on its own line, indented two past its `WHEN`. You get
it when a `WHEN` condition is a compound boolean (`AND`/`OR`), or when a
`WHEN … THEN …` row would not fit the width limit.

Both forms in one query: the second `CASE` goes long because its second `WHEN`
is compound, even though every row would have fit:

```sql
select order_id, total, case when total >= 1000 then 'large' when total >= 100 then 'medium' when total > 0 then 'small' else 'invalid' end as order_size, case when status = 'complete' then 1 when status = 'pending' and not is_archived then 2 else 99 end as status_rank from orders;
```

```sql
SELECT order_id
     , total
     , CASE WHEN total >= 1000 THEN 'large'
            WHEN total >= 100  THEN 'medium'
            WHEN total > 0     THEN 'small'
            ELSE 'invalid'
       END AS order_size
     , CASE WHEN status = 'complete'
              THEN 1
            WHEN status = 'pending'
             AND NOT is_archived
              THEN 2
            ELSE 99
       END AS status_rank
FROM orders;
```

`CASE` is never left alone on a line: the first `WHEN` always stays with it.

Here is the width trigger on its own: no compound condition, just a result string
too long for the line:

```sql
select order_id, case when total >= 1000 then 'a really quite long result string that pushes this row over the configured width limit' when total > 0 then 'small' else 'none' end as bucket from orders;
```

```sql
SELECT order_id
     , CASE WHEN total >= 1000
              THEN 'a really quite long result string that pushes this row over the configured width limit'
            WHEN total  > 0
              THEN 'small'
            ELSE 'none'
       END AS bucket
FROM orders;
```

## Window functions

`OVER` takes a space before its paren, because it is a keyword, not a function name. A
window that fits stays on one line. One that does not breaks at window sub-clause
boundaries, with continuation lines aligned under `PARTITION`. The `AS` alias
still joins the select list's alias column, measured against the last line:

```sql
select customer_id, order_id, order_date, total, row_number() over (partition by customer_id order by order_date desc) as rn, sum(total) over (partition by customer_id order by order_date rows between unbounded preceding and current row) as running_total, lag(order_date) over (partition by customer_id order by order_date) as prev_order_date from orders;
```

```sql
SELECT customer_id
     , order_id
     , order_date
     , total
     , ROW_NUMBER() OVER (PARTITION BY customer_id ORDER BY order_date DESC) AS rn
     , SUM(total) OVER (PARTITION BY customer_id ORDER BY order_date
                        ROWS BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW)    AS running_total
     , LAG(order_date) OVER (PARTITION BY customer_id ORDER BY order_date)   AS prev_order_date
FROM orders;
```

The frame clause is the first thing to move down when a window is too wide.

## CTEs

Each CTE opens with `name AS (`, indents its body two, and closes with `)` at the
statement's anchor column. A blank line separates CTEs from each other and from
the final `SELECT`, and the separator comma opens the next CTE's line. The one
exception is a `WITH` that belongs to a `CREATE ... AS` or an `INSERT`: there the
query is the statement's body, so the last `)` meets it with no blank line.
`--blank-after-with` changes that blank line and no other: `drop` writes none anywhere
(a subquery's included), and `add` writes one in a `CREATE ... AS` and before an `INSERT` too (see
[blank_after_with](#blank-after-with-the-line-between-the-last-cte-and-its-query)).

```sql
with monthly_revenue as (select customer_id, date_trunc('month', order_date) as month, sum(total) as revenue from orders group by 1, 2), top_customers as (select customer_id from monthly_revenue group by customer_id having sum(revenue) > 10000) select m.customer_id, m.month, m.revenue from monthly_revenue m join top_customers t on t.customer_id = m.customer_id order by m.customer_id, m.month;
```

```sql
WITH monthly_revenue AS (
  SELECT customer_id
       , DATE_TRUNC('month', order_date) AS month
       , SUM(total)                      AS revenue
  FROM orders
  GROUP BY 1, 2
)

, top_customers AS (
  SELECT customer_id
  FROM monthly_revenue
  GROUP BY customer_id
  HAVING SUM(revenue) > 10000
)

SELECT m.customer_id
     , m.month
     , m.revenue
FROM monthly_revenue m
JOIN top_customers   t ON t.customer_id = m.customer_id
ORDER BY m.customer_id
       , m.month;
```

The `AS` column inside `monthly_revenue` is computed from that CTE's items alone.
`top_customers` and the final `SELECT` each resolve their own columns; the
brackets keep them apart.

`WITH RECURSIVE` gets the same layout, with the set operator inside the CTE body
following the usual blank-line rule:

```sql
with recursive tree as (select id, parent_id, 1 as depth from nodes where parent_id is null union all select n.id, n.parent_id, t.depth + 1 from nodes n join tree t on t.id = n.parent_id) select id, depth from tree order by depth;
```

```sql
WITH RECURSIVE tree AS (
  SELECT id
       , parent_id
       , 1 AS depth
  FROM nodes
  WHERE parent_id IS NULL

  UNION ALL

  SELECT n.id
       , n.parent_id
       , t.depth + 1
  FROM nodes n
  JOIN tree  t ON t.id = n.parent_id
)

SELECT id
     , depth
FROM tree
ORDER BY depth;
```

### Subqueries

A derived table opens inline after `(`, aligns its body to its own `SELECT`, and
drops the closing `)` to a line of its own, with the alias and `ON` following it
there. Scalar, `IN (…)` and `EXISTS (…)` subqueries close inline instead:

```sql
select u.id, u.email, recent.last_order_date, (select count(*) from support_tickets st where st.user_id = u.id) as ticket_count from users u join (select customer_id, max(order_date) as last_order_date from orders group by customer_id) recent on recent.customer_id = u.id where u.id in (select user_id from subscriptions where plan = 'premium');
```

```sql
SELECT u.id
     , u.email
     , recent.last_order_date
     , (SELECT COUNT(*)
        FROM support_tickets st
        WHERE st.user_id = u.id) AS ticket_count
FROM users u
JOIN (SELECT customer_id
           , MAX(order_date) AS last_order_date
      FROM orders
      GROUP BY customer_id
     ) recent ON recent.customer_id = u.id
WHERE u.id IN (SELECT user_id
               FROM subscriptions
               WHERE plan = 'premium');
```

A derived table is deliberately excluded from the `FROM` block's alias and `ON`
columns: its alias sits on the closing-paren line, anchored to the subquery.

An inline `VALUES` list, in `FROM` or as a join source, is laid out the same way
with one row per line and the same leading commas `INSERT ... VALUES` uses. The
alias keeps its `AS` or lacks it as written; a list of one row stays on one line:

```sql
select g.a from (values (1, 2), (3, 4)) g (a, b) join t x on x.a = g.a;
```

```sql
SELECT g.a
FROM (VALUES (1, 2)
           , (3, 4)
     ) g(a, b)
JOIN t x ON x.a = g.a;
```

## INSERT, UPDATE, DELETE

`INSERT INTO table` takes its own line. A column list that fits the width stays on
that line; a longer one takes the `CREATE TABLE` block below, with the paren
ending the first line, the first column indented four, leading commas for the
rest and the closing `)` alone. The `SELECT` or `VALUES` then starts at column 1.
Rows of an `INSERT ... VALUES` stack one per line with leading commas, like a
select list.

`UPDATE … SET` stacks assignments with the `=` aligned, and an `UPDATE ... FROM`
with two sources or a join lays them out with the `SELECT` join block. `DELETE
FROM` is followed by a normal `WHERE` clause.

```sql
insert into daily_revenue (report_date, channel, revenue, order_count) select order_date, channel, sum(total), count(*) from orders where order_date = current_date - 1 group by order_date, channel;
update products set price = price * 1.05, updated_at = current_timestamp where category = 'electronics' and discontinued = false;
delete from daily_revenue where report_date < '2026-01-01' and channel = 'legacy';
```

```sql
INSERT INTO daily_revenue (report_date, channel, revenue, order_count)
SELECT order_date
     , channel
     , SUM(total)
     , COUNT(*)
FROM orders
WHERE order_date = CURRENT_DATE - 1
GROUP BY order_date
       , channel;

UPDATE products
SET price      = price * 1.05
  , updated_at = CURRENT_TIMESTAMP
WHERE category     = 'electronics'
  AND discontinued = FALSE;

DELETE FROM daily_revenue
WHERE report_date < '2026-01-01'
  AND channel     = 'legacy';
```

The blank lines between those three statements are not from the input, which had
none. sqlalign puts exactly one blank line between two statements when **both are
multi-line** (whether or not it had to lay either out: a gap of none and a gap of four
are the same file), and leaves adjacency alone otherwise. A line that holds only blanks
counts as a blank line. `--blank-lines-between-statements N` forces a fixed count
instead, and `--max-blank-lines N` cuts every longer run to N
([whitespace and blank lines](#whitespace-and-blank-lines)).

## MERGE

`MERGE INTO`, `USING` and every `WHEN` branch start a line at column 1, and a
branch's `THEN` stays on its `WHEN` line. The branch's action (`SET`, the
column list, `VALUES`) is indented two under it. The `ON` block uses
`WHERE`-clause geometry: `ON` and `AND` right-aligned to end at column 5, with
the operators padded. `SET` behaves exactly like an `UPDATE`, and the `INSERT`
column list and `VALUES` tuple stay on one line while they fit, like an
`INSERT`'s. Aliases print as written, as in a `SELECT`:

```sql
merge into daily_revenue tgt using staging_daily_revenue src on tgt.report_date = src.report_date and tgt.channel = src.channel when matched then update set revenue = src.revenue, order_count = src.order_count, updated_at = current_timestamp when not matched then insert (report_date, channel, revenue, order_count) values (src.report_date, src.channel, src.revenue, src.order_count);
```

```sql
MERGE INTO daily_revenue tgt
USING staging_daily_revenue src
   ON tgt.report_date = src.report_date
  AND tgt.channel     = src.channel
WHEN MATCHED THEN UPDATE
  SET revenue     = src.revenue
    , order_count = src.order_count
    , updated_at  = CURRENT_TIMESTAMP
WHEN NOT MATCHED THEN INSERT
  (report_date, channel, revenue, order_count)
  VALUES (src.report_date, src.channel, src.revenue, src.order_count);
```

## CREATE TABLE

One column per line. The first is indented 4, the leading commas sit at column 3,
and three columns align: name, type, then constraints. A table-level constraint
is the last list item.

```sql
create table daily_revenue (report_date date not null, channel varchar(50) not null, revenue numeric(12,2) default 0, order_count int default 0, created_at timestamp default current_timestamp, primary key (report_date, channel));
```

```sql
CREATE TABLE daily_revenue (
    report_date DATE           NOT NULL
  , channel     VARCHAR(50)    NOT NULL
  , revenue     NUMERIC(12, 2) DEFAULT 0
  , order_count INT            DEFAULT 0
  , created_at  TIMESTAMP      DEFAULT CURRENT_TIMESTAMP
  , PRIMARY KEY (report_date, channel)
);
```

Note `NUMERIC(12,2)` became `NUMERIC(12, 2)`: inline lists always take a space
after the comma.

On Redshift, constraints align **per kind** rather than sharing one column, and
table attributes follow the closing paren, one clause per line. `ENCODE` values
are keywords of the dialect, so they take `keyword_case` like the rest (`az64` is `AZ64`
under upper, `lzo` is `LZO`); a word that is not one of the encodings Redshift documents
keeps its case:

```sql
create table fact_orders (order_id bigint not null, customer_id bigint not null encode az64, order_date date not null encode az64, total numeric(12, 2) encode az64, channel varchar(32) encode lzo) diststyle key distkey (customer_id) compound sortkey (order_date, customer_id);
```

```sql
CREATE TABLE fact_orders (
    order_id    BIGINT NOT NULL
  , customer_id BIGINT NOT NULL ENCODE AZ64
  , order_date  DATE   NOT NULL ENCODE AZ64
  , total       NUMERIC(12, 2)  ENCODE AZ64
  , channel     VARCHAR(32)     ENCODE LZO
)
DISTSTYLE KEY DISTKEY (customer_id)
COMPOUND SORTKEY (order_date, customer_id);
```

The `NOT NULL` column is measured over only the three lines that carry it; the
`ENCODE` column over only the four that carry it. That is why `total` and
`channel` have no `NOT NULL` gap to pay for.

## CREATE INDEX and ALTER TABLE

A `CREATE INDEX` stays on one line while it fits. A partial index's `WHERE` drops to
a line of its own as soon as the whole statement would pass the width. A statement
whose head passes it on its own breaks before `ON`, and an `ON` row that still
passes it stacks the column list the way `CREATE TABLE` stacks its columns:

```sql
create unique index orders_customer_order_date_status_uniq on sales.customer_orders (customer_id, order_date, status, region) where status != 'cancelled';
```

```sql
CREATE UNIQUE INDEX orders_customer_order_date_status_uniq
ON sales.customer_orders (customer_id, order_date, status, region)
WHERE status != 'cancelled';
```

An `ALTER VIEW v AS SELECT ...` is laid out as a `CREATE VIEW` is, its query under the
head.

An `ALTER TABLE` with one action keeps it on the head's row while it fits; with two
or more, or one that passes the width, each action takes a row of its own, the
first indented four and the rest behind a leading comma. An action is not itself
broken:

```sql
alter table sales.customer_orders add column fulfilment_warehouse_code varchar(32) not null default 'main';
```

```sql
ALTER TABLE sales.customer_orders
    ADD COLUMN fulfilment_warehouse_code VARCHAR(32) NOT NULL DEFAULT 'main';
```

## plpgsql `$$` bodies

sqlalign parses the body between `$$ … $$` and formats it with the same engine it
uses at the top level, rather than treating it as an opaque string. Header clauses
each get their own line. The body is indented the way a T-SQL body is: statements sit
one step (`indent_width`) in from `BEGIN` and `END`, each nested `IF`, loop and
`BEGIN ... END` one step further, a declaration one step under `DECLARE`, with no
blank line between the elements of the body, and `$$;` closes at column 1.

```sql
create or replace function get_customer_ltv(p_customer_id int) returns numeric language plpgsql as $$ declare v_ltv numeric; begin select sum(total) into v_ltv from orders where customer_id = p_customer_id and status = 'complete'; if v_ltv is null then v_ltv := 0; end if; return v_ltv; end; $$;
```

```sql
CREATE OR REPLACE FUNCTION get_customer_ltv(p_customer_id INT)
RETURNS NUMERIC
LANGUAGE plpgsql
AS $$
DECLARE
  v_ltv NUMERIC;
BEGIN
  SELECT SUM(total) INTO v_ltv
  FROM orders
  WHERE customer_id = p_customer_id
    AND status      = 'complete';
  IF v_ltv IS NULL THEN v_ltv := 0; END IF;
  RETURN v_ltv;
END;
$$;
```

A one-line `IF ... THEN ...; END IF;` stays on one line when it fits (`--if-layout
expanded` lays it out on rows; a T-SQL `IF` is always on rows); `LANGUAGE`
stays on the side of the body where it was written; `body_indent` sets how far the
statements sit in from `BEGIN` and `END` (unset, one `indent_width`). The `WHERE` clause inside the body is aligned
by the same rules as one at the top level. A larger body shows the full treatment: `DELETE`, an `INSERT` with its
column list, `GET DIAGNOSTICS`, and an `IF`/`THEN`/`ELSE` block:

```sql
create procedure refresh_daily_revenue(target_date date) language plpgsql as $$ declare row_count int; begin delete from daily_revenue where report_date = target_date; insert into daily_revenue (report_date, channel, revenue, order_count) select order_date, channel, sum(total), count(*) from orders where order_date = target_date group by order_date, channel; get diagnostics row_count = row_count; if row_count = 0 then raise warning 'no orders found for %', target_date; else raise notice 'loaded % rows', row_count; end if; end; $$;
```

```sql
CREATE PROCEDURE refresh_daily_revenue(target_date DATE)
LANGUAGE plpgsql
AS $$
DECLARE
  row_count INT;
BEGIN
  DELETE FROM daily_revenue
  WHERE report_date = target_date;
  INSERT INTO daily_revenue (report_date, channel, revenue, order_count)
  SELECT order_date
       , channel
       , SUM(total)
       , COUNT(*)
  FROM orders
  WHERE order_date = target_date
  GROUP BY order_date
         , channel;
  GET DIAGNOSTICS row_count = ROW_COUNT;
  IF row_count = 0 THEN
    RAISE WARNING 'no orders found for %', target_date;
  ELSE
    RAISE NOTICE 'loaded % rows', row_count;
  END IF;
END;
$$;
```

### 1.7's body layout

Before 1.8 a `$$` body was flush: statements at the margin, a blank line between the
elements, `THEN` on a row of its own. Three settings bring that back, together:

```toml
body_indent = 0
body_blank_lines = 1
then_placement = "own_line"
```

```sql
CREATE PROCEDURE refresh_daily_revenue(target_date DATE)
LANGUAGE plpgsql
AS $$

DECLARE row_count INT;

BEGIN

DELETE FROM daily_revenue
WHERE report_date = target_date;

GET DIAGNOSTICS row_count = ROW_COUNT;

IF row_count = 0
  THEN RAISE WARNING 'no orders found for %', target_date;
  ELSE RAISE NOTICE 'loaded % rows', row_count;
END IF;

END;
$$;
```

`then_placement = "inline"` (the default) keeps `THEN` on the condition's row, and
the statements go one step under it. A condition too wide for `THEN` to follow it, or
one that ends in a line comment, puts `THEN` on a row of its own either way, level
with its `IF`. An `IF` you wrote on one line stays on one line when it fits.

Three things about this layout to know before relying on it:

- **`body_indent = 0` is not limited to `$$` bodies.** It also flushes T-SQL routine
  bodies: the statements sit level with `BEGIN` and `END` instead of one `indent_width`
  in (`IF`, `BEGIN` and `SELECT` all at the margin, as in the example above). A
  project that formats both dialects from one `.sqlalign.toml` cannot get 1.7's
  `$$` look without flattening T-SQL too; give the `$$` files their own config
  directory, or accept the indented default for both. `body_blank_lines` and
  `then_placement` touch only `$$` bodies.
- **Blank lines you wrote between a `$$` body's elements are not kept.** `body_blank_lines`
  sets one fixed rhythm between the elements, as 1.7 did; a body has no setting that
  preserves where you put them. A T-SQL body keeps one where you wrote one, or takes
  `tsql_body_blank_lines`.
- **A long `IF` or `ELSIF` condition breaks** before its `OR`s (its `AND`s when it has no `OR`),
  each part under the first, and `SELECT ... INTO`, `RETURN QUERY` and a `FOR ... IN` query have
  the layout of a query, a step in ([body_query_placement](#body-query-placement-the-query-in-a-body)
  puts the last two on the row of their words). A body with `body_indent` set (1.7's look) keeps both on one
  row, as 1.7 did. Everything else a body statement lays out in the width left at its own depth: a
  tab counts as `indent_width` columns, so an `INSERT` two `IF`s down wraps sooner than
  one at the top. A `body_indent` you set keeps the whole width at every depth,
  as 1.7 did.

One header normalization to know about: `LANGUAGE 'plpgsql'` loses its quotes and
comes back as `LANGUAGE plpgsql`. The quoted form is legacy syntax; the Postgres
and Redshift docs both use the unquoted one.

`--no-format-bodies` turns body formatting off. Note what that does: the whole
`CREATE FUNCTION`/`CREATE PROCEDURE` statement is left byte-identical, header
included, while other statements in the same file still format.

## Stability

**A patch release changes output only to repair.** Pin `sqlalign~=1.8.0` and a
1.8.x upgrade changes a file in just three cases, each listed under "Output changes"
in the changelog:

- a broken guarantee: an earlier 1.8 release changed a token or the text of a
  string, reported a statement as passed through that was not byte-identical, or
  changed its own output on a second run;
- a regression from the previous minor release: something 1.7 formatted or left
  alone that 1.8 declines, stops on, or rewrites wrongly;
- a defect in a feature first shipped in 1.8, where the output contradicts the
  documented style.

Anything else that changes output waits for a minor release.

**A minor release can move a statement from handled to declined.** 1.8 reports a
layout it gave up on (it would have respelt `a ^ 2`, `TOP 10`) as a decline,
where 1.7 counted it as handled: the text is unchanged, but `--max-declines 0` now
exits `3` on a file that passed before. Ratchet the limit to the new count.

**Apart from the year's style release, a minor release changes output only in two
named ways**, each listed under "Output changes" in
[CHANGELOG.md](../../CHANGELOG.md):

- a statement that used to be declined (passed through untouched) now formats;
- output that broke the documented style or a guarantee is fixed.

**A new layout decision waits for the year's style release.** This applies from
the release after 1.8. A change to how a construct that already formats correctly
is laid out lands only in the first minor release of a calendar year. Before that
it ships behind an opt-in `--preview` flag (`preview = true` in `.sqlalign.toml`),
so you can try it first. The flag arrives with the first change that needs it.
Today there is nothing behind it, so it does not exist yet. 1.8 is the last
release to change default layout outside this rule; what it moved is under
"Output changes" in the changelog.

**If `--check` gates CI,** pin the minor version (`sqlalign~=1.8.0`) and upgrade
it in its own commit, after running `sqlalign --diff .` to see what would move.

The patch guarantee is a property of the test suite, not only a promise.
`samples/queries.sql` and `tests/fixtures/expected/` are hand-formatted and
compared **byte for byte**, and they run as their own CI job. A change to the
layout, even one nobody intended, turns that job red before it can reach a
release. The goldens are the specification; the code is what has to agree with
them.

There is deliberately no `style_version` key to pin. A version selector is worth
having the day there are two styles to select between and not before: today it
would be a setting with one value, a second code path with nothing in it, and a
promise to maintain old layouts forever that this project has not made. The
release policy above is the guarantee; the config file does not need to restate
it.

## Comments

A comment is never lost, duplicated or moved to another statement. An own-line
comment stays on its own line before the same token; a trailing comment stays at
the end of the same row (it may move right, never to another row). Where the layout
has a row for it, it is placed there: between the clauses of a query, around `UNION`
and `MERGE` branches, between and at the end of CTEs, before the `;`, in a
`CREATE TABLE` (after `(`, on a column, before `)`, on `DISTSTYLE` and `SORTKEY`),
after a `CASE` or subquery item, and two to a row (`/* a */ -- b`, or two block
comments before an item; a `--` comment ends its row, so nothing follows it there; a run on
a row of its own or after a leading comma takes a row per comment above the next item),
and right after the `(` of a CTE, which keeps it above the query's first word. A comment inside a function call,
an `IN` list, a parenthesised predicate or an operator chain keeps that expression as
written. A comment after `DISTINCT` or `TOP n` counts as one after `SELECT`; one inside a derived table
or `LATERAL` subquery is placed like one in a CTE body. Where one comes before the query's
first word, the query starts on the row below its `(`, under the comment; it has no place
there when the query is a `UNION`, a `WITH` or a `VALUES` list. A comment before the final
`;` keeps the `;` after it, on a row of its own. A position with no row declines that
statement byte for byte, with `comment on line N` in the warning; never the procedure
or the file around it.

## What the style deliberately does not do

**It cannot change what your SQL means.** Every formatted statement is re-parsed
and compared against the input as a syntax tree, and that tree is what "means" is
measured by. Anything that would differ is discarded and the original bytes are
kept. Identifiers, string literals, cast form (`::` versus `CAST`), `GROUP BY`
reference form, comments and the alias names you chose all survive exactly as
written, and so does the `AS` before a select-list alias: `select 1 x` stays
`1 x` and `select 1 as x` stays `1 AS x`. (The `AS` before a table alias, and before a `PIVOT` or `UNPIVOT` alias, is
written back as it was.)

Some spellings collapse before that comparison exists: `!=` against `<>`, and `AS`
before a table alias. The parser stamps the spelling you wrote and the renderer
prints it back, so the output differs from the input only in whitespace and
keyword case; there is no setting to pick one (1.8 removed `neq_style`,
`table_alias_style` and `decimal_style`). Type names
collapse too (`int` and `integer`), but sqlalign prints the one you wrote.

**It does not lint.** sqlalign will not unify your cast styles, insert missing
aliases, turn `JOIN` into `INNER JOIN`, or make `GROUP BY` references consistent.
That is sqlfluff's job, and the two are designed to run together.

**It declines what it cannot reproduce exactly.** A construct the engine does not
model passes through byte-identical, with a warning on stderr and exit code 0.
A partitioned table is one such construct today:

```sql
create table t (a int) partition by range (a);
```

```sql
create table t (a int) partition by range (a);
```

```
sqlalign: query.sql: line 1: unsupported construct (table property: PARTITIONED BY), passed through: create table t (a int) partition by range (a)
```

Nothing was reformatted and nothing was mangled. The rest of the file still
formats normally.

## What you can configure

Fifteen settings change the style itself. Each is a CLI flag and a `.sqlalign.toml`
key (or a `[tool.sqlalign]` key in `pyproject.toml`), and each can also arrive via
a preset. `sqlalign --show-config file.sql` prints what is actually in effect.

| Flag | Config key | Default | Changes |
|---|---|---|---|
| `--no-align` | `align` | `true` | all column padding, on or off |
| `--align-targets a,b,…` | `align_targets` | all but `table_names`, `trailing_comments`, `values` | which columns are padded |
| `--comma-position` | `comma_position` | `leading` | where the separator comma sits |
| `--boolean-operator-position` | `boolean_operator_position` | `leading` | where `AND`/`OR` sit |
| `--layout-style` | `layout_style` | `hanging` | hang continuations from their opener, or indent them in blocks |
| `--operator-position` | `operator_position` | `leading` | where `\|\|` and arithmetic operators sit |
| `--on-placement` | `on_placement` | `inline` | whether a join's `ON` rides the table line |
| `--keyword-case` | `keyword_case` | `upper` | case of keywords (`upper`, `lower`, `preserve`, `capitalize`), and of functions and types unless the next two set them |
| `--function-case` | `function_case` | `keyword` | case of built-in function names: follow `keyword_case`, or `upper`, `lower`, `preserve`, `capitalize` |
| `--type-case` | `type_case` | `keyword` | case of built-in type names: follow `keyword_case`, or `upper`, `lower`, `preserve`, `capitalize` |
| `--then-placement` | `then_placement` | `inline` | whether a `$$` body's `IF` keeps `THEN` on the condition's row |
| `--identifier-case` | `identifier_case` | `preserve` | case of unquoted names, where the dialect folds them |
| `--literal-case` | `literal_case` | `follow` | case of `TRUE`, `FALSE` and `NULL`: follow `keyword_case`, or `preserve`, `upper`, `lower` |
| `--extra-keywords` | `extra_keywords` | none | words to case as keywords (a comma-separated list on the command line) |
| `--extra-functions` | `extra_functions` | none | functions to case as built-in ones are |
| `--max-blank-lines N` | `max_blank_lines` | unset | the most blank lines in a row; a longer run is cut, and a file loses the ones it begins with |
| `--no-strip-trailing-whitespace` | `strip_trailing_whitespace` | on | leave whitespace after a `;`, on a blank line and after a comment as written |
| `--final-newline` | `final_newline` | `keep` | `ensure` ends the file with exactly one line break |
| `--keep-blank-lines-in-statement` | `keep_blank_lines_in_statement` | off | keep a blank line written between two rows of one statement |
| `--keep-line-breaks` | `keep_line_breaks` | off | keep a break you wrote between two items of a list or clause |
| `--tsql-body-blank-lines N` | `tsql_body_blank_lines` | unset | the blank lines between a T-SQL body's statements |
| `--align-max-gap N` | `align_max_gap` | unset | the most spaces a column pads a row; a wider outlier sits out of the column |
| `--no-align-within-width` | `align_within_width` | on | pad every row to the widest one even past `width` |
| `--no-leading-comma-space` | `leading_comma_space` | on | whether a leading comma is followed by a space |
| `--blank-lines-between-clauses N` | `blank_lines_between_clauses` | `0` | blank rows above each clause of a query |
| `--semicolon-placement` | `semicolon_placement` | `inline` | whether a multi-row statement's `;` has a row of its own |
| `--other-off-markers` | `other_off_markers` | off | other formatters' off/on comments fence a region |
| `--format-script-bodies` | `format_script_bodies` | off | also lay out Snowflake Scripting, Databricks scripting and `DO $$` bodies |
| `--body-tabs` | `body_tabs` | `spaces` | whether a leading tab in a kept body statement becomes spaces |
| `--if-layout` | `if_layout` | `fit` | whether a one-line `IF` in a `$$` body stays on one row |
| `--column-list-layout` | `column_list_layout` | `fit` | expanded: one column per row in an INSERT, view, CTE or key column list |
| `--case-layout` | `case_layout` | `fit` | expanded: each WHEN, ELSE and END of a CASE on its own row |
| `--in-list-layout` | `in_list_layout` | `fit` | expanded: one item per row in an IN list of two or more |
| `--between-layout` | `between_layout` | `fit` | expanded: BETWEEN's AND on its own row |
| `--boolean-layout` | `boolean_layout` | `fit` | expanded: every AND and OR starts (or ends) a row |
| `--explain-placement` | `explain_placement` | `own_line` | whether the query after `EXPLAIN` starts on its own row |
| `--body-query-placement` | `body_query_placement` | `stepped` | whether the query of a `$$` body's `FOR ... IN` or `RETURN QUERY` starts on its own row |
| `--blank-after-with` | `blank_after_with` | `keep` | the blank line between the last CTE and its query |
| `--line-ending` | `line_ending` | `auto` | the line break written |
| `--select-placement` | `select_placement` | `inline` | whether the first select item rides the `SELECT` line |
| `--select-indent N` | `select_indent` | `2` | how far the list indents when it starts below `SELECT` |
| `--indent-width N` | `indent_width` | `2` | how far one step of indentation is |
| `--indent-style` | `indent_style` | `spaces` | whether indentation is spaces or tabs |
| `--clause-keyword-align` | `clause_keyword_align` | `left` | root clause keywords flush left, or in a river |
| `--river-gutter N` | `river_gutter` | `6` | the column a river aligns them to |

Most of what follows is generated from this one query, so you can compare the
outputs directly:

```sql
select cust.email, ord.total, ord.order_date from customers cust join orders ord on ord.customer_id = cust.customer_id left join shipping_addresses addr on addr.order_id = ord.order_id and addr.address_type = 'shipping' where ord.order_date >= '2026-07-01' and cust.segment = 'enterprise';
```

The default output, which is the baseline for every comparison that follows:

```sql
SELECT cust.email
     , ord.total
     , ord.order_date
FROM customers               cust
JOIN orders                  ord  ON ord.customer_id   = cust.customer_id
LEFT JOIN shipping_addresses addr ON addr.order_id     = ord.order_id
                                 AND addr.address_type = 'shipping'
WHERE ord.order_date >= '2026-07-01'
  AND cust.segment    = 'enterprise';
```

### align: turn the padding off

`--no-align` (or `align = false`) keeps sqlalign's line structure and emits one
space between tokens instead of padding into columns. This is what most published
SQL style guides ask for.

```sh
sqlalign --no-align query.sql
```

```sql
SELECT cust.email
     , ord.total
     , ord.order_date
FROM customers cust
JOIN orders ord ON ord.customer_id = cust.customer_id
LEFT JOIN shipping_addresses addr ON addr.order_id = ord.order_id
  AND addr.address_type = 'shipping'
WHERE ord.order_date >= '2026-07-01'
  AND cust.segment = 'enterprise';
```

Same lines, same breaks, no padding. Note that the trailing `AND` condition, which
had been right-aligned under `ON`, falls back to a two-space indent.

### align_targets: keep some columns, drop others

`--align-targets` takes a comma-separated list. Anything you leave out collapses
to a single space; `--no-align` is the shorthand for leaving them all out. An
unrecognised name is an error, not a silent no-op.

| Target | Aligns |
|---|---|
| `aliases` | `AS x` in a select list, and table aliases in `FROM`/`JOIN` |
| `operators` | `=`, `!=`, `<`, `LIKE`, `IS` … in `WHERE`/`ON`/`HAVING`/`CASE` |
| `join_conditions` | the `ON`/`AND` column across a whole `FROM` block |
| `case_results` | `THEN` in a short-form `CASE` |
| `column_types` | column types in `CREATE TABLE` |
| `column_constraints` | `NOT NULL`/`DEFAULT`, and Redshift `ENCODE` |
| `column_aliases` | the alias column alone, inside a select list |
| `table_aliases` | the alias column alone, across a `FROM`/`JOIN` block |
| `table_names` | table names padded to a shared column (opt-in, not in the default set) |
| `trailing_comments` | the `--` notes at the end of consecutive rows, in one column (opt-in, not in the default set) |
| `values` | the cells of the rows of a `VALUES` list, column by column (opt-in, not in the default set) |

Keeping only the alias column:

```sh
sqlalign --align-targets aliases query.sql
```

```sql
SELECT cust.email
     , ord.total
     , ord.order_date
FROM customers               cust
JOIN orders                  ord ON ord.customer_id = cust.customer_id
LEFT JOIN shipping_addresses addr ON addr.order_id = ord.order_id
  AND addr.address_type = 'shipping'
WHERE ord.order_date >= '2026-07-01'
  AND cust.segment = 'enterprise';
```

The remaining examples need a query with more columns in play:

```sql
select o.order_id, sum(o.total) as revenue, count(*) as order_count, case when sum(o.total) >= 1000 then 'large' when sum(o.total) > 0 then 'small' else 'none' end as bucket from orders o join customers cust on cust.id = o.customer_id where o.status = 'complete' and o.channel = 'web' group by o.order_id;
```

Keeping only the operator column:

```sh
sqlalign --align-targets operators wide.sql
```

```sql
SELECT o.order_id
     , SUM(o.total) AS revenue
     , COUNT(*) AS order_count
     , CASE WHEN SUM(o.total) >= 1000 THEN 'large'
            WHEN SUM(o.total) > 0 THEN 'small'
            ELSE 'none'
       END AS bucket
FROM orders o
JOIN customers cust ON cust.id = o.customer_id
WHERE o.status  = 'complete'
  AND o.channel = 'web'
GROUP BY o.order_id;
```

The `WHERE` operators still line up; the `AS`, alias and `THEN` columns are gone.
That same query with everything **except** `case_results` shows how narrow a
single target's effect is: only the `THEN` column disappears:

```sh
sqlalign --align-targets aliases,operators,join_conditions,column_types,column_constraints wide.sql
```

```sql
SELECT o.order_id
     , SUM(o.total) AS revenue
     , COUNT(*)     AS order_count
     , CASE WHEN SUM(o.total) >= 1000 THEN 'large'
            WHEN SUM(o.total) > 0 THEN 'small'
            ELSE 'none'
       END          AS bucket
FROM orders    o
JOIN customers cust ON cust.id = o.customer_id
WHERE o.status  = 'complete'
  AND o.channel = 'web'
GROUP BY o.order_id;
```

The two DDL targets work the same way. Run the `CREATE TABLE` from earlier on this
page with `--align-targets column_types` and the type column survives while the
constraint column does not:

```sh
sqlalign --align-targets column_types table.sql
```

```sql
CREATE TABLE daily_revenue (
    report_date DATE NOT NULL
  , channel     VARCHAR(50) NOT NULL
  , revenue     NUMERIC(12, 2) DEFAULT 0
  , order_count INT DEFAULT 0
  , created_at  TIMESTAMP DEFAULT CURRENT_TIMESTAMP
  , PRIMARY KEY (report_date, channel)
);
```

and with `--align-targets column_constraints`, the reverse:

```sh
sqlalign --align-targets column_constraints table.sql
```

```sql
CREATE TABLE daily_revenue (
    report_date DATE       NOT NULL
  , channel VARCHAR(50)    NOT NULL
  , revenue NUMERIC(12, 2) DEFAULT 0
  , order_count INT        DEFAULT 0
  , created_at TIMESTAMP   DEFAULT CURRENT_TIMESTAMP
  , PRIMARY KEY (report_date, channel)
);
```

### comma_position: trailing commas

`--comma-position trailing` moves every separator comma to the end of the
preceding line. The item column does not move, and no other alignment changes:
only the comma travels.

```sh
sqlalign --comma-position trailing query.sql
```

```sql
SELECT cust.email,
       ord.total,
       ord.order_date
FROM customers               cust
JOIN orders                  ord  ON ord.customer_id   = cust.customer_id
LEFT JOIN shipping_addresses addr ON addr.order_id     = ord.order_id
                                 AND addr.address_type = 'shipping'
WHERE ord.order_date >= '2026-07-01'
  AND cust.segment    = 'enterprise';
```

### boolean_operator_position: trailing AND/OR

`--boolean-operator-position trailing` moves `AND`/`OR` to the end of the line
they follow. Conditions then start under the first condition rather than being
pushed right by the connective.

```sh
sqlalign --boolean-operator-position trailing query.sql
```

```sql
SELECT cust.email
     , ord.total
     , ord.order_date
FROM customers               cust
JOIN orders                  ord  ON ord.customer_id   = cust.customer_id
LEFT JOIN shipping_addresses addr ON addr.order_id     = ord.order_id AND
                                     addr.address_type = 'shipping'
WHERE ord.order_date >= '2026-07-01' AND
      cust.segment    = 'enterprise';
```

This setting and `comma_position` are independent, but the `trailing` preset sets
both at once.

### layout_style: block indentation

`layout_style = "block"` indents instead of hanging, the layout dbt's guide and sqlfluff
use:

```sql
SELECT
  o.id
  , CASE
    WHEN o.total > 100 THEN 'big'
    ELSE 'small'
  END AS size
FROM
  orders o
JOIN customers c ON c.id = o.customer_id
WHERE
  o.id IN (
    SELECT
      order_id
    FROM
      refunds
  )
```

- `SELECT`, `FROM`, `WHERE`, `GROUP BY`, `HAVING`, `ORDER BY`, `QUALIFY`, `WINDOW`, `SET`
  and `RETURNING` stand alone, their contents one `indent_width` below. A leading comma
  between joined tables stands at `FROM`.
- Several rows of `VALUES` stand under it, a step in.
- `LIMIT` and `OFFSET` share a row. `PIVOT` and `UNPIVOT` open a row. After
  `ON CONFLICT ... DO UPDATE`, `SET` and `WHERE` are a step in. T-SQL's `OFFSET` is a
  step in, under `ORDER BY`.
- A subquery, and any parenthesis that spans rows, opens at the end of a row and closes on
  its own row at that row's indent.
- A `CASE` that spans rows has its `WHEN` rows a step in and `END` at the indent of the row
  `CASE` is on (under the comma when the commas lead). A `WHEN` condition of several rows
  stands under `WHEN`, with `THEN` below it. A `THEN` or `ELSE` value that wraps outside
  brackets starts under its keyword.
- A `JOIN` stays level with `FROM`; a condition of several rows puts `ON` on its own row.
- In a `MERGE`, `ON` is a step in under `USING` and each `WHEN` stands at `MERGE`, its
  action a step in: `UPDATE SET` with the assignments below it, or `INSERT` with its column
  list and `VALUES`. In T-SQL `THEN` goes with the action, in the other dialects it stays
  with `WHEN`. The further rows of a `WHEN` condition stand level with `WHEN`. A column
  list that would pass `width` on the `INSERT` row opens a block, and an `OUTPUT` list of
  several rows stands under `OUTPUT`.
- The rows of `ALTER`, `GRANT` and `REVOKE` stay level with the verb, as sqlfluff has them;
  Databricks `ALTER` actions are a step in. `DECLARE`'s list is a step in. A statement the
  hanging layout writes on one row stays on one row.
- In the condition of a T-SQL `IF` or `WHILE`, in a routine body or outside one, each
  subquery opens the same way: the query a step in, `)` at the indent of the row its `(` is
  on. Once one opens, the condition's rows go where `LT02` wants them: under `IF` or
  `ELSE IF` a step in, the keyword alone on its row (it keeps the condition beside it when
  that begins with the bracket, as in `IF (SELECT ...) > 0`), and under `WHILE` level with
  it. No row is added or joined inside the condition, and one with nothing to open keeps the
  rows it was written on. A subquery with a comment
  beside its `(`, between the words of an expression or saying `-- sqlalign: skip` stays as
  written, as does the one-line `IF ... DROP` outside a routine.
- Changing back to the hanging layout leaves those conditions open: hanging keeps an `IF` or
  `WHILE` condition on the rows it is given. This is the one statement where changing
  `layout_style` back does not give the hanging output.
- `SELECT DISTINCT ON`'s parenthesis always spans rows, the one form `LT14` accepts
  anywhere in a file.
- Queries, `INSERT`, `UPDATE`, `DELETE`, `MERGE`, `ALTER`, `GRANT`, `DECLARE`,
  `CREATE TABLE`, `CREATE VIEW`, `ALTER VIEW` and `CREATE TABLE AS` are laid out this way, including
  those inside procedure bodies. A `VALUES` statement of its own,
  `CREATE TABLE ... PARTITION OF` and a statement with a comment between the words of an
  expression keep the hanging layout.
- A query is not aligned in columns: `align`, `align_targets`, `clause_keyword_align`,
  `select_placement` and `select_indent` have no effect on it. Where a row breaks for `width` is decided as in
  the hanging layout.

The generated `.sqlfluff` leaves `LT02` (indentation) and `LT14` (keyword position) on and
sets them to match. sqlfluff will report on the statements that keep the hanging layout,
and `--lint` still flags these block layouts:

- with leading commas, some comma-joined `LATERAL` subqueries;
- an `INSERT` whose column list spans rows (it wants the table name on its own row);
- a window that wraps in a `SELECT` item with another item after it;
- the `BEGIN` of an `IF` or `WHILE`, which sqlfluff wants a step in;
- a scalar subquery that is the only item of another;
- several rows of `VALUES`, with sqlfluff older than 4.6.0 (seen on 4.2.0 and 4.3.0): those
  releases want the rows level with `VALUES`, 4.6.0 a step in, and the layout follows 4.6.0.

### on_placement: drop ON below the table

`--on-placement own_line` moves each join's `ON` off the table line and onto its
own, right-aligned to end at column 5 like a `WHERE`. The alias column stays, and
the conditions now stack down the left margin instead of hanging off the right.

```sh
sqlalign --on-placement own_line query.sql
```

```sql
SELECT cust.email
     , ord.total
     , ord.order_date
FROM customers               cust
JOIN orders                  ord
   ON ord.customer_id   = cust.customer_id
LEFT JOIN shipping_addresses addr
   ON addr.order_id     = ord.order_id
  AND addr.address_type = 'shipping'
WHERE ord.order_date >= '2026-07-01'
  AND cust.segment    = 'enterprise';
```

The condition operators still align across the whole block.

### indent_width and indent_style: step width and tabs

An indent step is how far a nested construct sits in from the one that holds it:
a CTE or subquery body, a stacked list (a `CREATE TABLE`'s columns, an `INSERT`'s
column list), an own-line `ON`, a wrapped continuation, a `THEN` row and each level
of a procedure body. `--indent-width N` sets it (default 2). A column that hangs
from a word is alignment, and does not move: the select list under `SELECT `, a
leading comma, `AND` under `WHERE`.

```sh
sqlalign --indent-width 4 query.sql
```

```sql
WITH recent AS (
    SELECT id
         , total
    FROM orders
    WHERE total > 0
)

SELECT *
FROM recent;
```

`--indent-style tabs` writes each whole step that leads a line as one tab. A tab is
worth `indent_width` columns wherever the formatter counts, so `width` and the
alignment columns come out as they do with spaces of that width, and the output
read with each leading tab as `indent_width` spaces is the `spaces` output byte for
byte. What hangs after the indent stays spaces, as does any row padded out to an
alignment column (`AND` under an `ON`):

```sh
sqlalign --indent-style tabs --indent-width 4 query.sql
```

```text
WITH recent AS (
→SELECT id
→     , total
→FROM orders
→WHERE total > 0
)

SELECT *
FROM recent;
```

(`→` stands for one tab.) A subquery that hangs from a word, such as `IN (SELECT ...`,
is spaces, because its indent is a hang and not a step. A step that is not a whole
tab, as an odd `select_indent` or a `body_indent` under `indent_width`, is spaces
until the columns add up to one.

How it composes with the settings that already indent or align:

- `select_indent` is the select list's own width and `indent_width` does not move it.
  The `dbt` preset states 4; set both for a 4-column file.
- `river_gutter` is a column that keywords align to, not an indent, and is
  unchanged.
- `body_indent`, when set, is the body step in both grammars and wins over
  `indent_width`; unset, a body, `$$` or T-SQL, steps by `indent_width` per level. A
  `$$` body's nested blocks step by `indent_width` whatever `body_indent` is.
- `width` counts a tab as `indent_width` columns.
- The generated `.sqlfluff` does not map either setting. sqlfluff has not supported
  hanging indents since 2.0, so no `tab_space_size` or `indent_unit` makes LT02 agree
  with this layout, and LT02 stays excluded with the rest of `layout`. They map once
  the block layout (#336) exists.

### keyword_case: lowercase keywords

`--keyword-case lower` lowercases keywords, built-in function names and type names. No
setting recases identifiers, aliases or string literals. `--keyword-case preserve` leaves every
keyword in the case it was written in (including in a statement kept as written, a `GRANT`,
a `COPY`, a `$$` body), and `capitalize` writes each keyword word with a capital first letter
(`Select`, `Group By`). Both lay a statement out twice (once in each case) and read the
keywords from the difference, so they cost about four times the time of `upper` or `lower` (the result is formatted once more
to be sure it is a fixed point); a statement the two runs lay out differently, or whose result
formatting again would change, is passed through as written, with a warning (a known limitation,
not a finding to report). The generated
`.sqlfluff` follows `capitalize` (`capitalise`) and sets nothing for `preserve`, so your own policy
judges the keywords.

```sh
sqlalign --keyword-case lower query.sql
```

```sql
select cust.email
     , ord.total
     , ord.order_date
from customers               cust
join orders                  ord  on ord.customer_id   = cust.customer_id
left join shipping_addresses addr on addr.order_id     = ord.order_id
                                 and addr.address_type = 'shipping'
where ord.order_date >= '2026-07-01'
  and cust.segment    = 'enterprise';
```

Type names go with them, and so do the dialect's built-in function names, so
`SUM(o.total)` renders as `sum(o.total)` and `COUNT(*)` as `count(*)`. A function
you wrote is an identifier and keeps its spelling in either setting, as does any
schema-qualified call (`dbo.udf_GetTotal(o.id)`): on a case-sensitive collation
the name must match exactly. Under `--dialect tsql` a name is a built-in only if
Microsoft documents it as a Transact-SQL function; for the other dialects it is
a built-in if sqlglot or the vendor's function reference knows it:

```sql
create table daily_revenue (
    report_date date           not null
  , channel     varchar(50)    not null
  , revenue     numeric(12, 2) default 0
  , order_count int            default 0
  , created_at  timestamp      default current_timestamp
  , primary key (report_date, channel)
);
```

### align_max_gap: do not let one wide item set the column

By default a column is as wide as its widest row, so one long item pads every other
row out to it:

```sql
SELECT a                            AS x
     , bb                           AS y
     , cccccccccccccccccccccccccccc AS z
     , d                            AS w
     , ee                           AS v
FROM t;
```

`--align-max-gap N` (`align_max_gap = N`) caps the padding. The column is set by the
largest set of rows whose positions are within `N` columns of each other, and is the
widest position in that set, so no row is padded more than `N` spaces. A row outside the
set, wider or narrower, is an outlier: it does not set the column, and it is written one
space after what comes before it, as with `--no-align`. With `N = 3`:

```sql
SELECT a  AS x
     , bb AS y
     , cccccccccccccccccccccccccccc AS z
     , d  AS w
     , ee AS v
FROM t;
```

- **Unset is today's output.** `0` pads nothing; a gap wider than every row's is the
  unset output. It needs `align`, and applies to every target (aliases, operators, the
  `ON` column, column types and constraints, and the opt-in ones).
- **"Far" is the gap, per column.** It is not a ratio: positions are counted after the
  columns to the row's left have settled. When two sets are equally large, the one that
  pads fewer spaces in all wins, then the leftmost. So one narrow row does not switch
  alignment off for the rest, and one wide row does not set the width.
- **A continuation row is not a member.** An `AND` that starts in the `ON` column is
  padded to the column of the row it continues (an outlier join's own `ON`); it neither
  sets the column nor counts toward the gap.
- **The width cap still applies:** a column whose padding would pass `width` is
  released, as without this setting.
- **sqlfluff:** none. The alignment rules are `layout` rules (LT01 for padding), which the
  generated `.sqlfluff` leaves off.

### operator_position: trailing || and arithmetic

A chain of `||` or arithmetic operators too long for its row breaks with each operator
at the start of the next row. `--operator-position trailing` ends the row with it instead:

```sql
SELECT cust.first_name_as_registered ||
       ' ' ||
       cust.last_name_as_registered AS full_name
FROM customers cust;
```

It is a setting of its own, apart from `boolean_operator_position` (`AND` / `OR`), and no
preset sets it: the `trailing` preset keeps these operators leading, as before. sqlfluff's
LT03 has one `binary_operator` position for both kinds, so a team that turns the `layout`
rules back on sets the two alike.

### The *_layout switches: always one part to a row

By default (`fit`) a construct that fits its line stays on it. Each of these switches, set to
`expanded`, breaks its construct whether it fits or not. None adds or drops a word, and no
preset sets one. The select list needs no switch: it is one item to a row already.

| setting | what `expanded` breaks |
|---|---|
| `column_list_layout` | a bracketed list of two or more column names after `INSERT INTO t`, `CREATE VIEW v`, `CREATE TABLE t`, `REFERENCES t`, `PRIMARY KEY`, `UNIQUE`, or a CTE's name |
| `case_layout` | a `CASE` written on one line: each `WHEN`, the `ELSE` and the `END` |
| `in_list_layout` | a one-line `IN (...)` list of two or more values |
| `between_layout` | `BETWEEN`'s `AND` (a window frame's stays) |
| `boolean_layout` | every `AND` and `OR`, placed by `boolean_operator_position` |

```sh
sqlalign --case-layout expanded --in-list-layout expanded --boolean-layout expanded \
         --between-layout expanded query.sql
```

```sql
SELECT CASE WHEN a = 1 THEN 'one'
            WHEN a = 2 THEN 'two'
            ELSE 'many'
       END AS label
FROM t
WHERE region IN (
          'north'
        , 'south'
      )
  AND amount BETWEEN 1
                 AND 10;
```

A statement left as written, and the conditions and headers of a routine's control flow,
are not reached. **sqlfluff:** these are `layout` choices, so nothing is set in `.sqlfluff`.

### keep_line_breaks: your breaks stay

By default the layout decides where rows break, whatever the input did. With
`--keep-line-breaks`, a break you wrote between two items stays, even where both would fit
one row:

```sql
INSERT INTO t (id, kind,
               created_at)
SELECT 1
     , 2
     , 3;
```

A break is kept around a comma, an `AND` / `OR`, `||` and the arithmetic operators, `BETWEEN`'s
`AND`, before `WHEN`, `ELSE`, `THEN` and `END`, and before the `ORDER BY`, `PARTITION BY` or
frame inside `OVER (...)`. The separator goes where its setting puts it (`comma_position`,
`boolean_operator_position`, `operator_position`), and the column is the layout's. Breaks
anywhere else (between a clause word and its first item, say) are still the layout's to make.
The setting only ever adds rows: it never joins two the layout keeps apart, adds or drops a
word, or touches a gap with a comment. The output is stable: a second run changes nothing.
A statement left as written already keeps your breaks; the conditions and headers of a
routine's control flow are not reached. **sqlfluff:** these are `layout` choices, so nothing
is set in `.sqlfluff`.

### if_layout: a one-line IF in a $$ body

A `$$` body keeps an `IF c THEN stmt; END IF;` that the author wrote on one line as one
row when it fits (`fit`, the default). `--if-layout expanded` always lays an `IF` out on
rows:

```sql
-- fit                                   -- expanded
IF a > 1 THEN RETURN 1; END IF;          IF a > 1
                                           THEN RETURN 1;
                                         END IF;
```

An `IF` that was written on rows stays on rows either way. A T-SQL `IF` is always on
rows, and the `IF <test> DROP <object>` guard is left as written, so the setting changes
nothing there. **sqlfluff:** none (sqlfluff does not parse inside `$$`).

### explain_placement: the query after EXPLAIN

The query after `EXPLAIN [ANALYZE] [VERBOSE] [(options)]` starts on the row below the
words (`own_line`, the default). `--explain-placement inline` starts it on their row and
indents the rest of the query to the column it starts in, laid out in the width that is
left past the words:

```sql
-- own_line                    -- inline
EXPLAIN ANALYZE                EXPLAIN ANALYZE SELECT a
SELECT a                                            , b
     , b                                       FROM t
FROM t                                         WHERE x = 1;
WHERE x = 1;
```

Options written over several rows keep their own row. A line inside a string or a block
comment is not moved. T-SQL has no `EXPLAIN` form here. **sqlfluff:** none.

### body_query_placement: the query in a body

In a `$$` body the query of `FOR r IN SELECT ... LOOP` and of `RETURN QUERY SELECT ...`
starts a step under those words (`stepped`, the default). `--body-query-placement inline`
starts it on their row and indents the rest of the query to the column it starts in, laid
out in the width that is left past the words:

```sql
-- stepped                     -- inline
FOR r IN                       FOR r IN SELECT a
  SELECT a                                     , b
       , b                              FROM t
  FROM t                                LOOP
LOOP                             RAISE NOTICE 'x';
  RAISE NOTICE 'x';            END LOOP;
END LOOP;                      RETURN QUERY SELECT a
RETURN QUERY                                       , b
  SELECT a                                    FROM t;
       , b
  FROM t;
```

A query that starts with `WITH` and one with a `UNION` hang the same way, under
`layout_style = "block"` too. A query of one row, and one where a row would then end past
the width or the narrower layout is not available, is written `stepped`. `SELECT ... INTO a, b` is one
statement with its query and starts on its own row either way. `FOR ... IN EXECUTE`,
`RETURN QUERY EXECUTE`, a cursor or numeric range, and a query that does not begin with
`SELECT` or `WITH` (a parenthesised one, `VALUES`) are written as they are under either
value, as is a statement with a comment inside it. `LOOP` stays on its own row. A body with
`body_indent` set (1.7's look) is not touched. **sqlfluff:** none.

### blank_after_with: the line between the last CTE and its query

`keep`, the default, is the house rule: one blank line between the last CTE's `)` and its
query, wherever the `WITH` stands (a top-level `SELECT`, `UPDATE` or `DELETE`, or a
subquery's), and none where the query is the statement's body: inside a `CREATE ... AS`,
in `INSERT INTO t WITH ... SELECT`, and in `WITH ... INSERT`. `--blank-after-with drop`
writes none anywhere (the blank lines between two CTEs stay), and `add` writes one in
every place, including those three. Whitespace only.
**sqlfluff:** LT08 (a blank line after a CTE's closing bracket) is the matching rule; it
is a `layout` rule, so the generated `.sqlfluff` leaves it off and nothing needs mapping.

### align_within_width: padding past the width

`align_within_width` is `true` by default: a scope (a select list, a `FROM` block, a
`WHERE`) that padding would push past `width` is not padded at all. `--no-align-within-width`
(`align_within_width = false`) pads every row to the widest one whatever the width, which is
what 1.7 did. It needs `align`; `--no-align` turns alignment off everywhere and is a
separate setting. **sqlfluff:** padding is LT01, a `layout` rule, so nothing is mapped.

### leading_comma_space: `, b` or `,b`

`--no-leading-comma-space` (`leading_comma_space = false`) writes a leading comma against its
item: `,b` where the house layout writes `, b`. The item stays in its column and the comma moves
one column right, so a list still lines up with its first item. It applies to every list a
leading comma heads and does nothing under `comma_position = "trailing"`. Whitespace only.
**sqlfluff:** none of its rules asks for the space after a comma that leads a line (LT04 sets
only which side the comma is on), so nothing is mapped.

### blank_lines_between_clauses: a blank row above each clause

`--blank-lines-between-clauses N` writes N blank rows above each of `FROM`, `WHERE`,
`GROUP BY`, `HAVING`, `WINDOW`, `QUALIFY`, `ORDER BY`, `LIMIT`, `OFFSET`, `FETCH`, `SET`, `VALUES`
and `RETURNING` of the statement itself, and above a comment that stands on its own line over
one. A clause inside parentheses (a window's `ORDER BY`, a subquery, a CTE body) or under a
`MERGE` branch gets none. A `JOIN` belongs to its `FROM` and gets none; the rows around a `UNION` keep the one
blank row the house layout writes. It is separate from `keep_blank_lines_in_statement`, which
keeps the blank lines you wrote, and N cannot be more than `max_blank_lines`. **sqlfluff:** LT15
(`layout.newlines`, `maximum_empty_lines_inside_statements`) is raised to N in the generated
config.

### semicolon_placement: where a multi-row statement ends

`--semicolon-placement own_line` writes the `;` of a statement that spans several rows on a row
of its own, in the statement's column, and so does a `$$` routine's (`$$` then `;` below it); a
one-row statement keeps it at the end. **sqlfluff:** CV06
(`convention.terminator`) is the matching rule, a convention rule that stays on, and the generated
`.sqlfluff` sets `multiline_newline = True` under `own_line`.

### other_off_markers: other formatters' format-off comments

`-- sqlalign: off` and sqlfmt's `-- fmt: off` always fence a region that comes back as written.
`--other-off-markers` (`other_off_markers = true`) reads three more, each only when the
comment is alone on its line: Redgate SQL Prompt's `-- SQL Prompt formatting off` / `on`
([Redgate](https://www.red-gate.com/hub/product-learning/sql-prompt/how-to-apply-non-standard-sql-formatting-using-sql-prompt/)),
sql-formatter's `/* sql-formatter-disable */` / `/* sql-formatter-enable */`
([README](https://github.com/sql-formatter-org/sql-formatter)) and prettier-plugin-sql-cst's
`/* sql-parser-cst-disable */` / `/* sql-parser-cst-enable */`
([README](https://github.com/nene/prettier-plugin-sql-cst)). Prettier's own `-- prettier-ignore` is not
read: Prettier documents no SQL form of it. sqlfluff has no format-off marker (its `-- noqa` only
silences lint findings), so there is nothing to read from it.

Each tool's markers close only their own regions: see
[skipping a region or a file](getting-started.md#skipping-a-region-or-a-file).

### body_tabs: a tab in a kept body statement

A statement the formatter keeps as written in a procedure body (a `FETCH`, a kept `RAISERROR`) is
indented in the body's own columns, and a leading tab on its lines is written as spaces (one body
indent each, never inside a string or comment). `--body-tabs keep` (`body_tabs = "keep"`) leaves the
tab, as 1.7 did, mixed with the laid-out lines. Whitespace only. **sqlfluff:** LT02 and LT04 are
`layout` rules, so nothing is mapped.

### format_script_bodies: Snowflake, Databricks and `DO` bodies

`--format-script-bodies` (`format_script_bodies = true`) lays out the three bodies
`--no-format-bodies` never reached, the way a plpgsql `$$` body is laid out: the statements
`body_indent` (or one `indent_width`) in from `BEGIN` and `END`, `body_blank_lines` between the
elements, each SQL statement through the engine and what is not SQL cased in your layout. They are
Snowflake Scripting (`CREATE PROCEDURE ... AS $$ ... $$` in `LANGUAGE SQL`, and `EXECUTE IMMEDIATE
$$ ... $$`), Databricks SQL scripting (`BEGIN ... END`, alone or as the body of `CREATE PROCEDURE`)
and Postgres `DO [LANGUAGE plpgsql] $$ ... $$`. Off, the default, passes them through as every
earlier release did. What is declined stays as written, named. Letter case and layout only: no word
is added, dropped, respelt or reordered, so a body whose layout would move a word is declined and left as written, named: with `identifier_case = "upper"` (it would recase `col_a`), and, under `keyword_case = "upper"`, a hex or bit literal's lowercase prefix (`x'AB'`). **sqlfluff:** it cannot see inside a `$$` string and
the body layout is `layout` rules, so nothing is mapped. See [Scripting bodies](dialects.md#scripting-bodies).

### function_case and type_case: the two names

`keyword_case` sets the case of keywords. The names of the dialect's built-in
functions and of its built-in types follow it unless you say otherwise, one setting each:
`--function-case {keyword,upper,lower,preserve,capitalize}` and `--type-case
{keyword,upper,lower,preserve,capitalize}`. `keyword`, the default, follows `keyword_case`, so a
config that sets neither formats as before. `preserve` keeps the spelling you wrote.

**An explicit value wins.** Once `function_case` or `type_case` is `upper`, `lower` or
`preserve`, every built-in function or type name takes that case, including the ones
sqlfluff's own dialect lexes as keywords: T-SQL `CAST`, `COALESCE`, `ROW_NUMBER`, `RANK`,
`IDENTITY`, and Redshift `interval '1 day'`. The `max` of `nvarchar(max)` is part of the type, so `type_case` sets it, not `function_case`. Only the
default, `keyword`, makes them follow `keyword_case`. The generated `.sqlfluff` lists
those words in the keyword rule's `ignore_words` while the matching setting is not
`keyword`, so `--lint` agrees (the rule then skips those words wherever they stand,
`LEFT JOIN` included).

```sh
sqlalign --keyword-case upper --function-case lower --type-case lower query.sql
```

```sql
SELECT coalesce(sum(total), 0)::numeric(12, 2) AS paid
     , my_Rounding(total)                      AS r
FROM ledger
WHERE created > current_date - 7;
```

Only what the dialect ships is touched. A function you defined (`my_Rounding`), a
schema-qualified name (`app.Coalesce(a)`), a quoted name (`"upper"(a)`) and a type you
defined (`a::My_Type`, a `$$` body's `declare v My_Type`) are names: they keep their case
under every value, and so does a column that is spelled like a built-in (`select
t.Count`). So do the types an extension installs in PostgreSQL: `citext` and `ltree`,
and `hstore`, PostGIS's `geometry` and `geography` and pgvector's `vector`, which
sqlglot reads as types but PostgreSQL does not ship. They are names in every path
(laid out, in a `$$` body, in a cast). In the other dialects `geometry` and `geography`
are built-in types and follow `type_case`.

The words in the parentheses of a type of yours (`Foo(Bar, 3)`) and of an extension's
(`Geometry(Point, 4326)`) are names too, kept as written in every path.

`INTERVAL` is a type word like `TIMESTAMP`: `interval '1 day'`, `x::interval` and
`timestamp '2020-01-01'` follow `type_case` together. `INTERVAL 1 DAY`, with no string
after it, is an operator and follows `keyword_case`, and so does an interval's unit. `timestamp with time zone` and
`double precision` are one type and take the case together. The same two settings reach
every statement sqlalign writes: laid out, cased from its source, in a `$$` body and in a
T-SQL routine (a `RETURN` expression included), and the token guard accepts only that
case for those words.

**An unqualified call named like a built-in is the built-in's.** A function of yours
called bare as `Sum(y)` or `Coalesce(a, b)` is cased as the built-in is, because the
parse cannot tell them apart and the dialect does not either: every dialect sqlalign
formats folds an unquoted name, so the case never changes which function runs. A
PostgreSQL search path that puts your schema before `pg_catalog` is the one place a bare
name could be yours, and only its case moves. T-SQL needs a schema on a user scalar
function (`dbo.Sum(y)`), so a bare name there is the built-in; Databricks and
Snowflake resolve function names without regard to case. To keep a function exactly as
written, qualify it (`app.Sum(y)`) or quote it (`"Sum"(y)`); both are left alone under
every value.

`--lint` leaves the two case rules to your own `.sqlfluff` (see [the sqlfluff
page](sqlfluff.md#the-lines-to-add-to-your-sqlfluff)): sqlfluff cannot tell a built-in
function from yours.

### literal_case: TRUE, FALSE and NULL

The literals follow `keyword_case` unless `literal_case` says otherwise: `--literal-case
upper`, `lower` or `preserve` (each as it was written).

```sh
sqlalign --keyword-case upper --literal-case lower query.sql
```

```sql
SELECT id
     , null AS note
FROM users
WHERE active = true
  AND deleted_at IS null;
```

A literal is a value. The `NULL` of a column constraint (`x INT NULL`, `NOT NULL`, `ON
DELETE SET NULL`) is a keyword of its clause and follows `keyword_case`, which is how
sqlfluff splits them too (CP01 and CP04). A statement left as written keeps its own.
**sqlfluff:** `upper` or `lower` set CP04 (`capitalisation.literals`) to the same;
`preserve` excludes CP04.

### extra_keywords and extra_functions: your own words

A vendor's option value, or a function of your project, is a word sqlalign does not know.
List it, and it takes the keyword case (`extra_keywords`) or the function case
(`extra_functions`):

```toml
extra_keywords = ["hudi", "kafka"]
extra_functions = ["my_rounding"]
```

```sh
sqlalign --dialect databricks --extra-keywords hudi --extra-functions my_rounding query.sql
```

A word is matched by where it stands, never by its spelling alone, because the same word is
often a column's name:

- an extra keyword is cased only where the statement reads it as a bare value word
  (`USING hudi`, `USING kafka`), and not where it is a column, table, alias or any
  other name, so `SELECT hudi FROM t` keeps `hudi`;
- an extra function is cased only where it is called (`my_rounding(x)`), not as a column of
  that name, and not behind a schema (`app.my_rounding(x)`), which names your own object.
  A call with `OVER`, `FILTER` or `WITHIN GROUP` is a call like any other. A T-SQL table with
  an old-style hint (`FROM my_rounding (NOLOCK)`) is a table, and keeps its name.

Strings, quoted names and comments are never touched. A statement or clause sqlalign keeps as
raw text is not searched, since it cannot tell a name from a word there. So a listed call
inside an `EXPLAIN` statement keeps its case. A statement it leaves as written stays so: in Snowflake, one that reads `FROM TABLE(my_rounding(x))` or
`JOIN TABLE(...)` is not laid out, so the call keeps its case. Under
`keyword_case = "preserve"` the words stay as written.

### identifier_case: fold the names the dialect folds

A database folds an unquoted name: Postgres and Redshift to lower case, Snowflake to
upper case. `Customers`, `CUSTOMERS` and `customers` are one table. `--identifier-case`
writes every unquoted name in the case its dialect keeps it in, and nothing else:

```sh
sqlalign --dialect postgres --identifier-case lower query.sql
sqlalign --dialect snowflake --identifier-case upper query.sql
```

```sql
-- input
select Cust.ID, Cust."Mixed Case" as Total from Customers Cust where Cust.Segment = 'Enterprise';

-- postgres, lower                          -- snowflake, upper
SELECT cust.id                              SELECT CUST.ID
     , cust."Mixed Case" AS total                , CUST."Mixed Case" AS TOTAL
FROM customers cust                         FROM CUSTOMERS CUST
WHERE cust.segment = 'Enterprise';          WHERE CUST.SEGMENT = 'Enterprise';
```

The default is `preserve`: every name stays as it was written, as it always did.

- **The value is the dialect's own fold, or `preserve`.** `upper` on Postgres would not
  change what the database reads, but it would write every name in the one case the
  database does not keep it in, and a name written `ORDERS` reads as another table to
  whoever adds the quotes next week. Asking for it is an error, and so is `lower` on
  Snowflake.
- **Redshift's `enable_case_sensitive_identifier` is safe.** With it on, a quoted name keeps
  its case and an unquoted name still folds to lower case (the AWS documentation says so),
  so `lower` changes nothing the database reads there.
- **T-SQL and Databricks refuse the setting.** Whether `Orders` and `orders` are one name
  there depends on a collation (T-SQL) or on a session setting and the catalog
  (Databricks), which a formatter cannot see. `sqlalign` exits `2` and says so, rather
  than guess.
- **A routine's body folds too.** The names in a `$$` body that is laid out (plpgsql, SQL,
  Snowflake Scripting) take the same case as the header's, so a variable has one case in
  its declaration, its targets and its expressions. A statement kept as written keeps its
  names.
- **What never changes:** a quoted name (`"Mixed Case"`), a string, a comment, a `$$` body
  that is not laid out (a JavaScript or Python one, where case matters), a keyword, the name of a function or a type (`function_case` and `type_case` own those),
  a type you defined (`cast(b as MyType)` as much as `b::MyType`), a stage path
  (`@Stage/Path`), a JSON path key (`v:Name`), a variable or bind parameter (`@Var`, `:Bind`), the unit of
  a date function, a name with a letter outside ASCII, and a name with a template
  placeholder in it (`{{ prefix }}_orders`).
- **Casing never changes a name's width,** so no alignment column moves.
- **sqlfluff:** the generated `.sqlfluff` sets rule CP02 (`capitalisation.identifiers`)
  to the same case, so `--lint` agrees.

### trailing_comments: one column for the notes on consecutive rows

An opt-in alignment target. By default a `--` note stays one space after its row's code,
so notes on consecutive rows end up ragged. Listing `trailing_comments` puts them in one
column:

```sh
sqlalign --align-targets aliases,operators,join_conditions,case_results,column_types,column_constraints,table_aliases,column_aliases,trailing_comments query.sql
```

```sql
CREATE TABLE orders (                         CREATE TABLE orders (
    id                 INT -- the key             id                 INT           -- the key
  , customer_reference TEXT NOT NULL -- who   ->  , customer_reference TEXT NOT NULL -- who placed it
  , placed             DATE -- when                , placed             DATE          -- when
);                                            );
```

A run is rows that each end in a note, with no row without one between them. A note that
spans rows, and a block comment that ends a terminated statement's last row, are not
aligned. A run whose padding would pass `width` is not padded, as for every target.
`align = false` turns it off with the rest.

### values: the cells of a VALUES list, column by column

Also opt-in. Each column of the rows of a `VALUES` list starts in one place:

```sql
INSERT INTO scores (id, name, score)
VALUES (1,   'ann',         10.5)
     , (22,  'bo',          7)
     , (333, 'christopher', 100.25);
```

It applies to a list of two or more rows with the same number of cells (two or more),
each cell on one row. Any other list is laid out as before. Cells are left-aligned, and
the padding comes after the comma.

### Whitespace and blank lines

Five settings decide what is left of the whitespace around the layout. None of them
changes a word, and none touches whitespace that is data: a string, a quoted name, a
`$$` body and the lines of a block comment are never entered. What each does to a
statement sqlalign does not lay out (one it declines, a command it keeps as written, one
it only recases, a `$$` body under `format_dollar_bodies = false`):

| Setting | A statement left as written |
|---|---|
| `strip_trailing_whitespace` | keeps every row of itself, from its first word to its last. The blanks before it and after its `;` or its trailing comment go like anywhere else. `-- sqlalign: skip` is stricter: the statement and what follows it on its last row are byte-identical. |
| `max_blank_lines` | its own blank lines are not counted or cut; the run before it and the run after it are |
| `keep_blank_lines_in_statement` | nothing to do: it keeps the blank lines it was written with |
| `tsql_body_blank_lines` | a routine kept as written keeps its body as written; one that is laid out takes the count |
| `final_newline` | the file's end is the file's: it applies after a left-as-written last statement too |

Text in an `-- sqlalign: off` region and outside `--lines` is not touched at all, and
`final_newline` leaves a file whose last piece is one of those, and a file that ends
inside an unterminated string or comment, as written.

- **`strip_trailing_whitespace`** (on) removes whitespace after a `;`, on a line that
  holds nothing else, after a comment (sqlfluff LT01). A T-SQL `GO` line keeps the rest of its line as written.
  `--no-strip-trailing-whitespace` leaves all of it as written. A `$$` body is not
  entered, and a T-SQL body statement kept as written keeps its own rows; whitespace after a template tag's closing
  delimiter goes like any line end, inside the tag it stays.
- **`final_newline`** (`keep`): `ensure` ends the file with exactly one line break
  (sqlfluff LT12). A file with none gets one, a file that ends in four keeps one, and an
  empty file stays empty.
- **`max_blank_lines`** (unset): a longer run of blank lines, between statements and in a
  T-SQL body, is cut to this many, and the blank lines a file begins with go
  (sqlfluff LT13 and LT15). A count the style forces (`blank_lines_between_statements`,
  `body_blank_lines`, `tsql_body_blank_lines`) above it is an error. Inside a `$$` body
  the count is `body_blank_lines`, which this bounds.
- **`keep_blank_lines_in_statement`** (off): a blank line written between select items,
  joins or predicates is written again at the row break where its token landed,
  whichever way the commas and `AND` / `OR` sit, up to `max_blank_lines`. The row the
  layout writes in one piece (`f(a, b)`) has no break to hold it, and loses the line.
- **`tsql_body_blank_lines`** (unset): an integer puts exactly that many blank lines
  between the statements of a T-SQL procedure, function or trigger body (and of a
  script-level `BEGIN ... END`). Unset is the house rule: one beside a multi-line
  statement, one where you wrote one, none between one-liners. It is its own setting
  because `body_blank_lines` defaults to 0, the packed `$$` body, which would strip the
  blank lines every T-SQL body has today. A blank line between a comment and the
  statement it was written apart from is kept either way, up to `max_blank_lines`.

The rule between statements does not depend on any of this: two multi-line statements
get exactly one blank line (`blank_lines_between_statements` unset) whether or not
sqlalign had to lay either out, and a line of blanks between two statements is a blank line.
A comment block after a statement belongs to the gap: the blank lines before it follow the rule, and
the ones between it and its statement are kept (up to `max_blank_lines`), or held to N when `blank_lines_between_statements = N` is set. Blank lines before a T-SQL
`GO` are not a gap: the line follows the one it ends. The data after a `COPY ... FROM STDIN;` is not
sqlalign's to space.

**sqlfluff:** the generated config sets LT15's limits (`maximum_empty_lines_between_statements`,
`maximum_empty_lines_between_batches`, `maximum_empty_lines_inside_statements`, and the minimum when `blank_lines_between_statements`
is set) from these settings; LT01, LT12 and LT13 take no options, and sqlalign's output
satisfies them under the defaults above (LT12 under `final_newline = "ensure"`). All four
are `layout` rules, so they only speak when you turn the `layout` group back on.

### Presets

If one of the six presets is close enough, start there and override the rest.
`--preset NAME` on the command line, or `preset = "name"` in a config file.

| Preset | Sets |
|---|---|
| `house` | nothing set, so the default style on this page applies |
| `compact` | `align = false` |
| `trailing` | `comma_position = "trailing"`, `boolean_operator_position = "trailing"` |
| `dbt` | `keyword_case = "lower"`, `comma_position = "trailing"`, `align = false` |

`--preset dbt` on the same query:

```sh
sqlalign --preset dbt query.sql
```

```sql
select cust.email,
       ord.total,
       ord.order_date
from customers cust
join orders ord on ord.customer_id = cust.customer_id
left join shipping_addresses addr on addr.order_id = ord.order_id
  and addr.address_type = 'shipping'
where ord.order_date >= '2026-07-01'
  and cust.segment = 'enterprise';
```

Precedence runs built-in defaults, then preset, then config file, then
command-line flags, so a flag always wins.

### Spellings sqlalign keeps as written

sqlglot's parser collapses `!=` and `<>`, `AS` before a table alias, and the type
names (`int` and `integer`, `decimal` and `numeric`) to a single node, erasing which
spelling you wrote. sqlalign stamps the spelling as it parses and prints it back, so
a repository that writes `<>` stays `<>`, a statement that writes both keeps each,
an alias keeps or lacks its `AS`, and `decimal` stays `decimal`. There is no setting
that picks one: sqlalign changes layout, spacing and letter case and never which
words are written (1.8 removed `neq_style`, `table_alias_style` and
`decimal_style`). A convention about those words belongs to a linter: sqlfluff's
CV01 for `<>` against `!=`, AL01 for `AS` on a table alias.
