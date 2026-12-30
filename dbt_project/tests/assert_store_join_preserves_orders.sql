-- dbt singular data test for the DII shop model (v1.1 · 30/12/2026).
-- Contract: one row per eligible order_id, with business_date and net_cents preserved
-- when the store dimension is attached.
--
-- v1.1 Upgrade over v1.0:
--   1. Groups and joins strictly on `order_id` instead of `(order_id, business_date)`.
--      In v1.0, a date-shift or NULL `business_date` bug split 1 order into 2 unlinked
--      FULL OUTER JOIN rows (inflating failing_keys by 2x) because `NULL = NULL` is UNKNOWN.
--   2. Classifies exact `failure_reason` for deterministic triage and unit-test minimization.
with expected as (
    select
        order_id,
        count(*) as n,
        min(business_date) as min_business_date,
        max(business_date) as max_business_date,
        sum(net_cents) as cents
    from {{ ref('stg_orders') }}
    group by order_id
),
observed as (
    select
        order_id,
        count(*) as n,
        min(business_date) as min_business_date,
        max(business_date) as max_business_date,
        sum(net_cents) as cents
    from {{ ref('int_orders_with_store') }}
    group by order_id
)
select
    coalesce(e.order_id, o.order_id) as order_id,
    e.min_business_date as expected_business_date,
    o.min_business_date as observed_business_date,
    coalesce(e.n, 0) as expected_rows,
    coalesce(o.n, 0) as observed_rows,
    e.cents as expected_cents,
    o.cents as observed_cents,
    coalesce(o.cents, 0) - coalesce(e.cents, 0) as delta_cents,
    case
        when coalesce(e.order_id, o.order_id) is null then 'null_business_key'
        when e.n is null then 'unexpected_extra_order'
        when o.n is null or o.n = 0 then 'missing_order_after_join'
        when e.n != 1 then 'duplicate_order_in_expected'
        when o.n > 1 then 'fanout_duplicate_after_join'
        when e.min_business_date is null
          or o.min_business_date is null
          or e.min_business_date is distinct from o.min_business_date
          or e.max_business_date is distinct from o.max_business_date then 'business_date_shifted_or_null'
        when e.cents is null or o.cents is null then 'null_amount'
        else 'amount_mismatch'
    end as failure_reason
from expected as e
full outer join observed as o
    on e.order_id is not distinct from o.order_id
where e.order_id is null
   or o.order_id is null
   or e.n is distinct from 1
   or o.n is distinct from 1
   or e.min_business_date is null
   or o.min_business_date is null
   or e.min_business_date is distinct from e.max_business_date
   or o.min_business_date is distinct from o.max_business_date
   or e.min_business_date is distinct from o.min_business_date
   or e.cents is null
   or o.cents is null
   or e.cents is distinct from o.cents
