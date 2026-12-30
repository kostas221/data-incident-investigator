select
    invoice_date,
    sum(invoice_cents) as invoiced_cents
from {{ ref('int_invoices_with_payments') }}
group by invoice_date
