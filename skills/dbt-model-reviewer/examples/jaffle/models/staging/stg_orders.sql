select
    id as order_id,
    customer_id,
    lower(trim(status)) as status,
    amount as order_total,
    created_at
from {{ source('raw', 'orders') }}
