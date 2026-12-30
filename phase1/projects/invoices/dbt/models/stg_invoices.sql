-- Only posted invoices are eligible for the invoiced-amount metric.
select
    invoice_date,
    invoice_cents,
    source_relation,
    invoice_id
from {{ source('billing', 'invoice_extract') }}
where invoice_status = 'posted'
