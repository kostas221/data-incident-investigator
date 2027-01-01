-- Bug variant: omits the status = 'completed' filter, pulling cancelled/pending orders into staging.
select
    order_id,
    store_id,
    store_code,
    ordered_at,
    cast(timezone('Europe/Athens', ordered_at) as date) as business_date,
    gross_cents,
    refund_cents,
    gross_cents - refund_cents as net_cents
from {{ source('shop', 'orders') }}
