{{
    config(
        materialized = 'incremental',
        incremental_strategy = 'insert_overwrite',
        schema = 'staging',
        partition_by = {
            'field': 'activity_date_jst',
            'data_type': 'date',
            'granularity': 'day',
        },
        cluster_by = ['game_id', 'user_id'],
    )
}}

with active_users as (
    select user_id
    from {{ ref('stg_users') }}
),

{% if is_incremental() %}
    incremental_cutoff as (
        select
            date_sub(
                coalesce(max(existing.activity_date_jst), date('1970-01-01')),
                interval {{ var('incremental_lookback_days', 3) }} day
            ) as min_activity_date_jst
        from {{ this }} as existing
    ),

{% endif %}
daily_events as (
    select
        e.user_id,
        e.event_date_jst as activity_date_jst,
        countif(e.event_type = 'login') as login_count,
        countif(e.event_type = 'stage_clear') as stage_clear_count,
        countif(e.event_type = 'stage_fail') as stage_fail_count,
        count(*) as total_event_count
    from {{ ref('stg_events') }} as e
    where
        exists (
            select 1
            from active_users as u
            where u.user_id = e.user_id
        )
        {% if is_incremental() %}
            and e.event_date_jst >= (select c.min_activity_date_jst from incremental_cutoff as c)
        {% endif %}
    group by
        e.user_id,
        e.event_date_jst
),

daily_payments as (
    select
        p.user_id,
        date(p.paid_at_jst) as activity_date_jst,
        count(*) as payment_count,
        cast(sum(p.amount_jpy) as numeric) as daily_revenue_jpy
    from {{ ref('stg_payments') }} as p
    where
        exists (
            select 1
            from active_users as u
            where u.user_id = p.user_id
        )
        {% if is_incremental() %}
            and date(p.paid_at_jst) >= (select c.min_activity_date_jst from incremental_cutoff as c)
        {% endif %}
    group by
        p.user_id,
        date(p.paid_at_jst)
),

daily_tickets as (
    select
        t.user_id,
        date(t.created_at_jst) as activity_date_jst,
        count(*) as cs_ticket_count,
        countif(t.ticket_status != 'closed' and t.ticket_status != 'resolved') as open_cs_ticket_count
    from {{ ref('stg_cs_tickets') }} as t
    where
        exists (
            select 1
            from active_users as u
            where u.user_id = t.user_id
        )
        {% if is_incremental() %}
            and date(t.created_at_jst) >= (select c.min_activity_date_jst from incremental_cutoff as c)
        {% endif %}
    group by
        t.user_id,
        date(t.created_at_jst)
),

user_date_spine as (
    select distinct
        user_id,
        activity_date_jst
    from (
        select
            user_id,
            activity_date_jst
        from daily_events
        union all
        select
            user_id,
            activity_date_jst
        from daily_payments
        union all
        select
            user_id,
            activity_date_jst
        from daily_tickets
    )
),

summary as (
    select
        cast('{{ var("game_id", "chrono_quest") }}' as string) as game_id,
        s.user_id,
        s.activity_date_jst,
        coalesce(de.login_count, 0) as login_count,
        coalesce(de.stage_clear_count, 0) as stage_clear_count,
        coalesce(de.stage_fail_count, 0) as stage_fail_count,
        coalesce(de.total_event_count, 0) as total_event_count,
        coalesce(dp.payment_count, 0) as payment_count,
        coalesce(dp.daily_revenue_jpy, cast(0 as numeric)) as daily_revenue_jpy,
        coalesce(dt.cs_ticket_count, 0) as cs_ticket_count,
        coalesce(dt.open_cs_ticket_count, 0) as open_cs_ticket_count
    from user_date_spine as s
    left join daily_events as de
        on
            s.user_id = de.user_id
            and s.activity_date_jst = de.activity_date_jst
    left join daily_payments as dp
        on
            s.user_id = dp.user_id
            and s.activity_date_jst = dp.activity_date_jst
    left join daily_tickets as dt
        on
            s.user_id = dt.user_id
            and s.activity_date_jst = dt.activity_date_jst
)

select
    concat(game_id, '_', user_id, '_', cast(activity_date_jst as string)) as user_activity_id,
    game_id,
    user_id,
    activity_date_jst,
    login_count,
    stage_clear_count,
    stage_fail_count,
    total_event_count,
    payment_count,
    daily_revenue_jpy,
    cs_ticket_count,
    open_cs_ticket_count
from summary
