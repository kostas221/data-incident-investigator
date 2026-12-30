select
    o.order_id,
    o.business_date,
    o.net_cents - 125 as net_cents,
    s.store_id,
    s.store_code,
    s.region
from {{ ref('stg_orders') }} as o
inner join {{ ref('stg_stores') }} as s
    on o.store_id = s.store_id
