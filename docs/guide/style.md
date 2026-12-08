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
column per scope, wide enough for the longest entry.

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
buried in expression`. The `aliases` and `column_aliases` align targets cover the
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

In a JOIN's `ON`, which is aligned later, an `IN (...)` list or a subquery that
passes the width hangs from the row instead: the values or the body sit four
columns in from the closing `)`, which sits four in from the row. A subquery the
layout declines keeps its one line. `IN (SELECT ...)` and `EXISTS (...)` in a
`WHERE` are unchanged. An `IN (...)` list in a select item stacks the same way,
hanging from the item column.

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
alias follows `table_alias_style`; a list of one row stays on one line:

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
multi-line**, and leaves adjacency alone otherwise. `--blank-lines-between-statements N`
forces a fixed count instead.

## MERGE

`MERGE INTO`, `USING` and every `WHEN` branch start a line at column 1, and a
branch's `THEN` stays on its `WHEN` line. The branch's action (`SET`, the
column list, `VALUES`) is indented two under it. The `ON` block uses
`WHERE`-clause geometry: `ON` and `AND` right-aligned to end at column 5, with
the operators padded. `SET` behaves exactly like an `UPDATE`, and the `INSERT`
column list and `VALUES` tuple stay on one line while they fit, like an
`INSERT`'s. Aliases follow `table_alias_style`, as in a `SELECT`:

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
are identifiers, so they come through exactly as you wrote them: `az64` stays
lowercase, `AZ64` stays uppercase:

```sql
create table fact_orders (order_id bigint not null, customer_id bigint not null encode az64, order_date date not null encode az64, total numeric(12, 2) encode az64, channel varchar(32) encode lzo) diststyle key distkey (customer_id) compound sortkey (order_date, customer_id);
```

```sql
CREATE TABLE fact_orders (
    order_id    BIGINT NOT NULL
  , customer_id BIGINT NOT NULL ENCODE az64
  , order_date  DATE   NOT NULL ENCODE az64
  , total       NUMERIC(12, 2)  ENCODE az64
  , channel     VARCHAR(32)     ENCODE lzo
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
each get their own line, body statements sit at column 1 with blank lines between
them, and `$$;` closes at column 1.

```sql
create or replace function get_customer_ltv(p_customer_id int) returns numeric language plpgsql as $$ declare v_ltv numeric; begin select sum(total) into v_ltv from orders where customer_id = p_customer_id and status = 'complete'; if v_ltv is null then v_ltv := 0; end if; return v_ltv; end; $$;
```

```sql
CREATE OR REPLACE FUNCTION get_customer_ltv(p_customer_id INT)
RETURNS NUMERIC
LANGUAGE plpgsql
AS $$

DECLARE v_ltv NUMERIC;

BEGIN

SELECT SUM(total) INTO v_ltv
FROM orders
WHERE customer_id = p_customer_id
  AND status      = 'complete';

IF v_ltv IS NULL
  THEN v_ltv := 0;
END IF;

RETURN v_ltv;

END;
$$;
```

The `WHERE` clause inside the body is aligned by the same rules as one at the top
level. A larger body shows the full treatment: `DELETE`, an `INSERT` with its
column list, `GET DIAGNOSTICS`, and an `IF`/`THEN`/`ELSE` block:

```sql
create procedure refresh_daily_revenue(target_date date) language plpgsql as $$ declare row_count int; begin delete from daily_revenue where report_date = target_date; insert into daily_revenue (report_date, channel, revenue, order_count) select order_date, channel, sum(total), count(*) from orders where order_date = target_date group by order_date, channel; get diagnostics row_count = row_count; if row_count = 0 then raise warning 'no orders found for %', target_date; else raise notice 'loaded % rows', row_count; end if; end; $$;
```

```sql
CREATE PROCEDURE refresh_daily_revenue(target_date DATE)
LANGUAGE plpgsql
AS $$

DECLARE row_count INT;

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

IF row_count = 0
  THEN RAISE WARNING 'no orders found for %', target_date;
  ELSE RAISE NOTICE 'loaded % rows', row_count;
END IF;

END;
$$;
```

One header normalization to know about: `LANGUAGE 'plpgsql'` loses its quotes and
comes back as `LANGUAGE plpgsql`. The quoted form is legacy syntax; the Postgres
and Redshift docs both use the unquoted one.

`--no-format-bodies` turns body formatting off. Note what that does: the whole
`CREATE FUNCTION`/`CREATE PROCEDURE` statement is left byte-identical, header
included, while other statements in the same file still format.

## Stability

**A patch release never changes output.** Pin `sqlalign~=1.7.0` and every file
formats identically after any 1.7.x upgrade, so a patch upgrade cannot land a
reformatting commit in your repository.

**A minor release changes output only in two named ways**, each listed under
"Output changes" in [CHANGELOG.md](../../CHANGELOG.md):

- a statement that used to be declined (passed through untouched) now formats;
- output that broke the documented style or a guarantee is fixed.

**A new layout decision waits for the year's style release.** A change to how a
construct that already formats correctly is laid out lands only in the first
minor release of a calendar year. Before that it ships behind an opt-in
`--preview` flag (`preview = true` in `.sqlalign.toml`), so you can try it first.
The flag arrives with the first change that needs it. Today there is nothing
behind it, so it does not exist yet.

**If `--check` gates CI,** pin the minor version (`sqlalign~=1.7.0`) and upgrade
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

## What the style deliberately does not do

**It cannot change what your SQL means.** Every formatted statement is re-parsed
and compared against the input as a syntax tree, and that tree is what "means" is
measured by. Anything that would differ is discarded and the original bytes are
kept. Identifiers, string literals, cast form (`::` versus `CAST`), `GROUP BY`
reference form, comments and the alias names you chose all survive exactly as
written, and so does the `AS` before a select-list alias: `select 1 x` stays
`1 x` and `select 1 as x` stays `1 AS x`. (The `AS` before a table alias is
layout, so it is normalized by `table_alias_style`, and so is a `PIVOT` or
`UNPIVOT` alias.)

Some spellings collapse before that comparison exists, and are therefore
sqlalign's to pick rather than yours: `!=` against `<>`, and `AS` before a table
alias. Both are settings, `neq_style` and `table_alias_style`, rather than
accidents, precisely because the guarantee cannot reach them. Type names
collapse too (`int` and `integer`), but sqlalign prints the one you wrote.

**It does not lint.** sqlalign will not unify your cast styles, insert missing
aliases, turn `JOIN` into `INNER JOIN`, or make `GROUP BY` references consistent.
That is sqlfluff's job, and the two are designed to run together.

**It declines what it cannot reproduce exactly.** A construct the engine does not
model passes through byte-identical, with a warning on stderr and exit code 0.
A CTE column list is one such construct today:

```sql
with c(a, b) as (select 1, 2) select a from c;
```

```sql
with c(a, b) as (select 1, 2) select a from c;
```

```
sqlalign: query.sql: line 1: unsupported construct (CTE column list), passed through: with c(a, b) as (select 1, 2) select a f
```

Nothing was reformatted and nothing was mangled. The rest of the file still
formats normally.

## What you can configure

Eleven settings change the style itself. Each is a CLI flag and a `.sqlalign.toml`
key (or a `[tool.sqlalign]` key in `pyproject.toml`), and each can also arrive via
a preset. `sqlalign --show-config file.sql` prints what is actually in effect.

| Flag | Config key | Default | Changes |
|---|---|---|---|
| `--no-align` | `align` | `true` | all column padding, on or off |
| `--align-targets a,b,…` | `align_targets` | all but `table_names` | which columns are padded |
| `--comma-position` | `comma_position` | `leading` | where the separator comma sits |
| `--boolean-operator-position` | `boolean_operator_position` | `leading` | where `AND`/`OR` sit |
| `--on-placement` | `on_placement` | `inline` | whether a join's `ON` rides the table line |
| `--keyword-case` | `keyword_case` | `upper` | case of keywords, functions and types |
| `--select-placement` | `select_placement` | `inline` | whether the first select item rides the `SELECT` line |
| `--select-indent N` | `select_indent` | `2` | how far the list indents when it starts below `SELECT` |
| `--clause-keyword-align` | `clause_keyword_align` | `left` | root clause keywords flush left, or in a river |
| `--river-gutter N` | `river_gutter` | `6` | the column a river aligns them to |
| `--table-alias-style` | `table_alias_style` | `bare` | `FROM orders o` or `FROM orders AS o` |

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

### keyword_case: lowercase keywords

`--keyword-case lower` lowercases keywords, built-in function names and type names. No
setting recases identifiers, aliases or string literals.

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

### Settings sqlalign has to choose for you

`--neq-style {!=,<>,preserve}` and `--table-alias-style {bare,as}` exist because
sqlglot's parser collapses each of those pairs to a single node, erasing which
spelling you wrote. A spelling has to be picked when printing; `--neq-style
preserve` reads it back from each comparison instead, so a repository that
writes `<>` stays `<>`, and a statement that writes both keeps each.

Type names collapse the same way (`int` and `integer`, `decimal` and `numeric`),
but sqlalign puts back the spelling the statement used.
`--decimal-style {preserve,NUMERIC,DECIMAL}` is there to make `decimal`/`numeric`
uniform if you want it; the default keeps yours.
