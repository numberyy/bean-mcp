# BQL guide for bean-mcp

`beancount_query` runs one read-only statement: SELECT, JOURNAL or BALANCES.
Try the task tools first; they need no BQL.

## Shape

    SELECT <columns> [FROM #<table>] [WHERE <condition>]
           [GROUP BY <columns>] [ORDER BY <columns> [DESC]] [LIMIT <n>]

With no FROM, a query reads postings: one row per posting, with the columns
of its transaction. `beancount_describe_ledger` with section "bql" lists every
table and its columns.

## Rules that cause wrong answers

- Dates have no quotes: `date >= 2024-01-01`. Text has single quotes: `'EUR'`.
- For whole days use `date >= A AND date <= B`; both ends are inclusive.
  `date < X` and `CLOSE ON X` leave out day X.
- `~` is a regular expression match that ignores case. Anchor account
  patterns: `account ~ '^Expenses:Food'`.
- Signs follow Beancount: income, liabilities and equity are negative.
- Sum positions, not numbers, when currencies can differ: `sum(position)`
  keeps each currency apart; `sum(number)` adds them together.
- The `balance` column is a running total over every row. It is slow on a
  large ledger; use `sum(position)` with GROUP BY.

## Useful posting columns

date, flag, payee, narration, account, position, number, currency,
cost_number, cost_currency, price, tags, links, filename, lineno.
`entry_meta('key')` reads transaction metadata; `meta('key')` reads posting
metadata.

## Functions

- `units(x)`, `cost(x)`, `value(x)`: units, book value, market value.
- `convert(x, 'USD')`, `convert(x, 'USD', 2024-12-31)`: to one currency, at
  the latest price on or before the date.
- `year(date)`, `month(date)`, `quarter(date)` (such as `2024-Q1`), `lower(s)`.

## Examples

Spending per account in a quarter:

```sql
SELECT account, sum(position) AS total WHERE account ~ '^Expenses' AND date >= 2024-07-01 AND date <= 2024-09-30 GROUP BY account ORDER BY account
```

Spending per month in one currency:

```sql
SELECT year(date) AS year, month(date) AS month, sum(number) AS spent WHERE account ~ '^Expenses' AND currency = 'EUR' GROUP BY year, month ORDER BY year, month
```

Postings to one account in one month:

```sql
SELECT date, payee, narration, position WHERE account = 'Assets:EU:Fictbank:Checking' AND date >= 2024-05-01 AND date <= 2024-05-31 ORDER BY date
```

Holdings in units, at cost, and at market value in another currency:

```sql
SELECT account, units(sum(position)) AS units, cost(sum(position)) AS cost, convert(value(sum(position)), 'USD', 2024-12-31) AS usd WHERE account ~ '^Assets' AND date <= 2024-12-31 GROUP BY account
```

Transactions with a tag, a link, a flag or a metadata key:

```sql
SELECT date, narration WHERE 'trip-london-2024' IN tags
```

```sql
SELECT date, narration FROM #transactions WHERE flag = '!'
```

```sql
SELECT date, narration, entry_meta('iban') AS iban WHERE entry_meta('iban') IS NOT NULL
```

Price history of one commodity:

```sql
SELECT date, currency, amount FROM #prices WHERE currency = 'NORDX' ORDER BY date
```

Totals per quarter:

```sql
SELECT quarter(date) AS quarter, sum(position) AS total WHERE account ~ '^Income' AND year(date) = 2024 GROUP BY quarter ORDER BY quarter
```

## Limits

At most 4,000 characters and one statement. Each query has a time limit and
a memory limit. A page holds at most 500 rows and about 20,000 characters;
pass `next_cursor` for the next page.
