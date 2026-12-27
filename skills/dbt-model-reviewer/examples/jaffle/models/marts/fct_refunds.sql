select r.refund_id, r.order_id, r.amount
from {{ ref('stg_refunds') }} r
