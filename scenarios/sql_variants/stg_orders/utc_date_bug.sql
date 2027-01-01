-- Bug variant: casts ordered_at in UTC instead of Europe/Athens, shifting late-night orders by one day.
select
    order_id,
    store_id,
    store_code,
    ordered_at,
    cast(ordered_at at time zone 'UTC' as date) as business_date,
    gross_cents,
    refund_cents,
    gross_cents - refund_cents as net_cents
from {{ source('shop', 'orders') }}
where status = 'completed'
