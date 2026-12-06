-- Singular data quality test: every FX rate in dim_fx_rates must be positive, non-null, and JPY must equal 1.
select
    fx_rate_id,
    rate_date_jst,
    currency,
    fx_rate_to_jpy,
    is_forward_filled,
    source_name
from {{ ref('dim_fx_rates') }}
where
    fx_rate_to_jpy is null
    or fx_rate_to_jpy <= 0
    or (currency = 'JPY' and fx_rate_to_jpy != 1)
