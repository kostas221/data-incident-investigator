select
    i.invoice_date,
    i.invoice_cents,
    i.source_relation,
    i.invoice_id,
    coalesce(p.settled_payment_count, 0) as settled_payment_count,
    coalesce(p.settled_payment_cents, 0) as settled_payment_cents
from {{ ref('stg_invoices') }} as i
left join {{ ref('int_payment_summary') }} as p
    on i.source_relation = p.source_relation and i.invoice_id = p.invoice_id
