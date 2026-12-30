-- dbt singular data test for the DII second project (`invoices`, Scenarios B01 / B02).
-- Inspired by Fivetran dbt_quickbooks #120 & dbt_stripe multi-connection ID collisions.
-- Contract: one row per composite business key `(source_relation, invoice_id)`,
-- preserving `invoice_date` and `invoice_cents` after payment summary enrichment.
-- Legitimate multiple payments per invoice must be pre-aggregated by `(source_relation, invoice_id)`.
with expected as (
    select
        source_relation,
        invoice_id,
        count(*) as n,
        min(invoice_date) as min_invoice_date,
        max(invoice_date) as max_invoice_date,
        sum(invoice_cents) as cents
    from {{ ref('stg_invoices') }}
    group by source_relation, invoice_id
),
observed as (
    select
        source_relation,
        invoice_id,
        count(*) as n,
        min(invoice_date) as min_invoice_date,
        max(invoice_date) as max_invoice_date,
        sum(invoice_cents) as cents
    from {{ ref('int_invoices_with_payments') }}
    group by source_relation, invoice_id
)
select
    coalesce(e.source_relation, o.source_relation) as source_relation,
    coalesce(e.invoice_id, o.invoice_id) as invoice_id,
    coalesce(e.n, 0) as expected_rows,
    coalesce(o.n, 0) as observed_rows,
    e.cents as expected_cents,
    o.cents as observed_cents,
    coalesce(o.cents, 0) - coalesce(e.cents, 0) as delta_cents,
    case
        when coalesce(e.invoice_id, o.invoice_id) is null
          or coalesce(e.source_relation, o.source_relation) is null then 'null_business_key'
        when e.n is null then 'unexpected_extra_invoice'
        when o.n is null then 'missing_invoice_after_join'
        when e.n != 1 then 'upstream_duplicate_in_staging'
        when o.n > 1 then 'composite_key_fanout_duplicate'
        when e.min_invoice_date is null
          or o.min_invoice_date is null
          or e.min_invoice_date is distinct from o.min_invoice_date then 'invoice_date_shifted_or_null'
        when e.cents is null or o.cents is null then 'null_amount'
        else 'amount_mismatch'
    end as failure_reason
from expected as e
full outer join observed as o
    on e.source_relation is not distinct from o.source_relation
   and e.invoice_id is not distinct from o.invoice_id
where e.invoice_id is null
   or o.invoice_id is null
   or e.source_relation is null
   or o.source_relation is null
   or e.n is distinct from 1
   or o.n is distinct from 1
   or e.min_invoice_date is null
   or o.min_invoice_date is null
   or e.min_invoice_date is distinct from e.max_invoice_date
   or o.min_invoice_date is distinct from o.max_invoice_date
   or e.min_invoice_date is distinct from o.min_invoice_date
   or e.cents is null
   or o.cents is null
   or e.cents is distinct from o.cents
