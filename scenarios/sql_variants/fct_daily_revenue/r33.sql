select business_date, (sum(net_cents) // 100000) * 100000 as net_revenue_cents
from {{ ref('int_orders_with_store') }}
group by business_date
