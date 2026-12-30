select business_date, sum(net_cents) as net_revenue_cents
from {{ ref('int_orders_with_store') }}
where store_id <> 3
group by business_date
