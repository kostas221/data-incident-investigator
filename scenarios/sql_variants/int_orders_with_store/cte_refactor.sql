with orders as (
    select order_id, business_date, net_cents, store_id
    from {{ ref('stg_orders') }}
),

stores as (
    select store_id, store_code, region
    from {{ ref('stg_stores') }}
)

select
    orders.order_id,
    orders.business_date,
    orders.net_cents,
    stores.store_id,
    stores.store_code,
    stores.region
from orders
inner join stores
    on orders.store_id = stores.store_id
