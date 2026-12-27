-- Monthly revenue report (as first written by a coding agent)
WITH paid AS (
    SELECT o.order_id, o.customer_id, o.order_total, o.created_at
    FROM orders o
    WHERE o.order_id NOT IN (SELECT r.order_id FROM refunds r)
      AND o.status <> 'test'
)
SELECT
    DATE_TRUNC('month', p.created_at)  AS month,
    c.region,
    SUM(p.order_total)                 AS revenue,
    COUNT(*)                           AS orders
FROM paid p
JOIN order_items oi ON oi.order_id = p.order_id
LEFT JOIN customers c ON c.customer_id = p.customer_id
WHERE c.region = 'EMEA'
  AND YEAR(p.created_at) = 2026
GROUP BY 1, 2;
