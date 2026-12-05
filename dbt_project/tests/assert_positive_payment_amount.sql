-- Singular data quality test: every payment transaction in stg_payments must have a strictly positive JPY amount.
select
    payment_id,
    user_id,
    item_name,
    original_amount,
    currency,
    amount_jpy,
    paid_at_jst
from {{ ref('stg_payments') }}
where
    amount_jpy is null
    or amount_jpy <= 0
