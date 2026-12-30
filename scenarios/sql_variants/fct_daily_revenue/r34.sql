with daily as (
    select business_date, sum(net_cents) as total
    from {{ ref('int_orders_with_store') }}
    group by business_date
)
select business_date, sum(total) over (order by business_date rows unbounded preceding) as net_revenue_cents
from daily
