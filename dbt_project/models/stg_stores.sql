select
    store_id,
    store_code,
    store_name,
    region
from {{ source('shop', 'stores') }}
