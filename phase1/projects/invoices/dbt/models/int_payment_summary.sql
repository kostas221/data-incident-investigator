-- Keep distinct settled payments and aggregate them at the invoice grain.
select
    source_relation,
    invoice_id,
    count(*) as settled_payment_count,
    sum(payment_cents) as settled_payment_cents
from {{ source('billing', 'payments') }}
where payment_status = 'settled'
group by source_relation, invoice_id
