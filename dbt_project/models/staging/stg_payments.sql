{{
    config(
        materialized = 'view',
    )
}}

with source as (
    select
        payment_id,
        user_id,
        item_name,
        amount,
        currency,
        paid_at_utc
    from {{ source('raw_game_ops', 'raw_payments') }}
),

standardized as (
    select
        trim(payment_id) as payment_id,
        trim(user_id) as user_id,
        trim(item_name) as item_name,
        cast(amount as numeric) as original_amount,
        upper(trim(currency)) as currency,
        datetime(paid_at_utc, 'Asia/Tokyo') as paid_at_jst
    from source
    -- Anomalous non-positive refund rows are filtered out before currency conversion.
    where cast(amount as numeric) > 0
),

fx_rates as (
    select
        rate_date_jst,
        currency,
        fx_rate_to_jpy
    from {{ ref('dim_fx_rates') }}
),

converted as (
    select
        p.payment_id,
        p.user_id,
        p.item_name,
        p.original_amount,
        p.currency,
        fx.fx_rate_to_jpy,
        cast(round(p.original_amount * fx.fx_rate_to_jpy, 2) as numeric) as amount_jpy,
        p.paid_at_jst
    from standardized as p
    left join fx_rates as fx
        on
            p.currency = fx.currency
            and date(p.paid_at_jst) = fx.rate_date_jst
)

select
    payment_id,
    user_id,
    item_name,
    original_amount,
    currency,
    fx_rate_to_jpy,
    amount_jpy,
    paid_at_jst
from converted
