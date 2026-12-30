with store_day as (
    select business_date, store_id, sum(net_cents) as store_net_cents
    from {{ ref('int_orders_with_store') }}
    group by business_date, store_id
)
select business_date, sum(store_net_cents) // count(*) as net_revenue_cents
from store_day
group by business_date
