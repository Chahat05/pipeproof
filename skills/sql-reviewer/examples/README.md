# sql-reviewer example: a real run on the bundled synthetic shop data

Data: `tests/fixtures/make_fixtures.py` (2,000 orders, 300 customers, 4,313 order items, 61 refunds
of which one has a NULL order_id). Numbers below are produced by `scripts/build_examples.py`.

| query | rows returned | EMEA revenue Jan-Mar 2026 | EMEA orders |
|---|---:|---:|---:|
| `revenue_by_month.sql` (as written) | 0 | - | - |
| same, with only the NOT IN fixed | 3 | 361,697.83 | 1,085 |
| `revenue_by_month.fixed.sql` | 3 | 133,444.77 | 505 |

- The NOT IN bug (SR002) empties the whole report: one NULL in `refunds.order_id` makes every `NOT IN` UNKNOWN.
- The fan-out (SR001) then inflates revenue 2.71x: the proof query finds 1,281 orders repeated up to 4 times after joining order_items.
- The LEFT JOIN + WHERE (SR004) and YEAR() filter (SR005) do not change these totals on this data; they change
  semantics (silent inner join) and cost (no partition pruning) respectively.

Review output: [review.output.txt](review.output.txt)
