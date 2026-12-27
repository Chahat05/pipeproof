-- Same report after applying the review
WITH paid AS (
    SELECT o.order_id, o.customer_id, o.order_total, o.created_at
    FROM orders o
    WHERE NOT EXISTS (SELECT 1 FROM refunds r WHERE r.order_id = o.order_id)
      AND o.status IS DISTINCT FROM 'test'
      AND o.created_at >= DATE '2026-01-01' AND o.created_at < DATE '2027-01-01'
)
SELECT
    DATE_TRUNC('month', p.created_at)  AS month,
    c.region,
    SUM(p.order_total)                 AS revenue,
    COUNT(*)                           AS orders
FROM paid p
JOIN customers c ON c.customer_id = p.customer_id     -- inner join: EMEA-only is the intent
WHERE c.region = 'EMEA'
GROUP BY 1, 2;
