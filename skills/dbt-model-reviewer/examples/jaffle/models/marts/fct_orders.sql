{{ config(materialized='incremental') }}

select
    o.order_id,
    o.customer_id,
    o.created_at,
    o.order_total,
    sum(oi.quantity) as items,
    sum(o.order_total) as gross_revenue
from {{ ref('stg_orders') }} o
join {{ ref('stg_order_items') }} oi on oi.order_id = o.order_id
left join analytics.prod.dim_customers c on c.customer_id = o.customer_id
where c.region = 'EMEA'
{% if is_incremental() %}
  and o.created_at > (select max(created_at) from {{ this }})
{% endif %}
group by 1, 2, 3, 4
