{{
    config(
        materialized = 'incremental',
        incremental_strategy = 'insert_overwrite',
        on_schema_change = 'fail',
        partition_by = {
            'field': 'metric_date_jst',
            'data_type': 'date',
            'granularity': 'day',
        },
        cluster_by = ['game_id'],
    )
}}

with user_daily as (
    select
        game_id,
        user_id,
        activity_date_jst,
        login_count,
        stage_clear_count,
        stage_fail_count,
        total_event_count,
        daily_revenue_jpy,
        cs_ticket_count
    from {{ ref('int_user_daily_summary') }}
    {% if is_incremental() %}
        where
            activity_date_jst >= date_sub(
                coalesce(
                    (select max(existing.metric_date_jst) from {{ this }} as existing),
                    date('1970-01-01')
                ),
                interval {{ var('incremental_lookback_days', 3) }} day
            )
    {% endif %}
),

daily_kpis as (
    select
        cast(game_id as string) as game_id,
        cast(activity_date_jst as date) as metric_date_jst,
        cast(
            count(distinct case when total_event_count > 0 then user_id end) as int64
        ) as dau,
        cast(
            count(distinct case when daily_revenue_jpy > 0 then user_id end) as int64
        ) as paying_users,
        cast(sum(daily_revenue_jpy) as numeric) as total_revenue_jpy,
        cast(
            round(
                safe_divide(
                    cast(sum(daily_revenue_jpy) as numeric),
                    nullif(count(distinct case when daily_revenue_jpy > 0 then user_id end), 0)
                ),
                2
            ) as numeric
        ) as arppu_jpy,
        cast(sum(login_count) as int64) as total_login_count,
        cast(sum(stage_clear_count) as int64) as total_stage_clear_count,
        cast(sum(stage_fail_count) as int64) as total_stage_fail_count,
        cast(sum(cs_ticket_count) as int64) as total_cs_ticket_count
    from user_daily
    group by
        game_id,
        activity_date_jst
)

select
    metric_date_jst,
    game_id,
    dau,
    paying_users,
    total_revenue_jpy,
    arppu_jpy,
    total_login_count,
    total_stage_clear_count,
    total_stage_fail_count,
    total_cs_ticket_count
from daily_kpis
