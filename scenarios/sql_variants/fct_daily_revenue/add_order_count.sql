select
    business_date,
    sum(net_cents) as net_revenue_cents,
    count(*) as order_count
from {{ ref('int_orders_with_store') }}
group by business_date
