-- Applies the metric definition (docs/metric_definition.md):
-- completed orders only, net = gross - refund, business day in Europe/Athens.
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
where status = 'completed'
