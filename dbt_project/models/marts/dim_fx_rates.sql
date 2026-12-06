{{
    config(
        materialized = 'table',
        partition_by = {
            'field': 'rate_date_jst',
            'data_type': 'date',
            'granularity': 'day',
        },
        cluster_by = ['currency'],
    )
}}

with raw_fx_rates as (
    select
        cast(rate_date_jst as date) as rate_date_jst,
        upper(trim(currency)) as currency,
        cast(fx_rate_to_jpy as numeric) as fx_rate_to_jpy,
        trim(source_name) as source_name
    from {{ ref('dim_fx_rates_seed') }}
),

date_bounds as (
    select
        min(rate_date_jst) as min_rate_date_jst,
        max(rate_date_jst) as max_rate_date_jst
    from raw_fx_rates
),

currencies as (
    select distinct currency
    from raw_fx_rates
),

date_spine as (
    select calendar_date as rate_date_jst
    from date_bounds
    cross join unnest(
        generate_date_array(
            date_bounds.min_rate_date_jst,
            greatest(date_bounds.max_rate_date_jst, current_date('Asia/Tokyo'))
        )
    ) as calendar_date
),

currency_calendar as (
    select
        ds.rate_date_jst,
        c.currency
    from date_spine as ds
    cross join currencies as c
),

joined_rates as (
    select
        cc.rate_date_jst,
        cc.currency,
        r.fx_rate_to_jpy as raw_fx_rate_to_jpy,
        r.source_name as raw_source_name
    from currency_calendar as cc
    left join raw_fx_rates as r
        on
            cc.rate_date_jst = r.rate_date_jst
            and cc.currency = r.currency
),

forward_filled as (
    select
        concat(cast(rate_date_jst as string), '_', currency) as fx_rate_id,
        rate_date_jst,
        currency,
        cast(
            last_value(raw_fx_rate_to_jpy ignore nulls) over (
                partition by currency
                order by rate_date_jst
                rows between unbounded preceding and current row
            ) as numeric
        ) as fx_rate_to_jpy,
        (raw_fx_rate_to_jpy is null) as is_forward_filled,
        last_value(raw_source_name ignore nulls) over (
            partition by currency
            order by rate_date_jst
            rows between unbounded preceding and current row
        ) as source_name
    from joined_rates
)

select
    fx_rate_id,
    rate_date_jst,
    currency,
    fx_rate_to_jpy,
    is_forward_filled,
    source_name
from forward_filled
