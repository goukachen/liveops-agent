{{
    config(
        materialized = 'table',
        cluster_by = ['churn_risk_level', 'platform'],
    )
}}

with players as (
    -- Exclude username and any other PII fields from AI-facing marts.
    select
        user_id,
        platform,
        country,
        created_at_jst
    from {{ ref('stg_users') }}
),

user_ltv as (
    select
        user_id,
        cast(sum(amount_jpy) as numeric) as lifetime_value_jpy,
        count(*) as total_payment_count
    from {{ ref('stg_payments') }}
    group by user_id
),

user_events as (
    select
        user_id,
        countif(event_type = 'stage_fail') as total_stage_fail_count,
        max(event_timestamp_jst) as last_active_at_jst
    from {{ ref('stg_events') }}
    group by user_id
),

latest_stage_fail as (
    select
        user_id,
        stage_id as last_failed_stage_id,
        event_timestamp_jst as last_stage_fail_at_jst
    from {{ ref('stg_events') }}
    where event_type = 'stage_fail'
    qualify row_number() over (
        partition by user_id
        order by event_timestamp_jst desc
    ) = 1
),

open_tickets_agg as (
    select
        user_id,
        count(*) as open_ticket_count
    from {{ ref('stg_cs_tickets') }}
    where ticket_status in ('open', 'in_progress')
    group by user_id
),

latest_open_ticket as (
    select
        user_id,
        ticket_category as latest_open_ticket_category,
        ticket_message as latest_open_ticket_message,
        created_at_jst as latest_open_ticket_at_jst
    from {{ ref('stg_cs_tickets') }}
    where ticket_status in ('open', 'in_progress')
    qualify row_number() over (
        partition by user_id
        order by created_at_jst desc
    ) = 1
),

joined as (
    select
        p.user_id,
        p.platform,
        p.country,
        p.created_at_jst,
        coalesce(ltv.lifetime_value_jpy, cast(0 as numeric)) as lifetime_value_jpy,
        coalesce(ltv.total_payment_count, 0) as total_payment_count,
        coalesce(ev.total_stage_fail_count, 0) as total_stage_fail_count,
        lsf.last_failed_stage_id,
        lsf.last_stage_fail_at_jst,
        ev.last_active_at_jst,
        coalesce(ota.open_ticket_count, 0) as open_ticket_count,
        lot.latest_open_ticket_category,
        lot.latest_open_ticket_message,
        lot.latest_open_ticket_at_jst,
        case
            when
                coalesce(ota.open_ticket_count, 0) > 0
                and (
                    coalesce(ev.total_stage_fail_count, 0) > 0
                    or lot.latest_open_ticket_category = 'bug_report'
                )
                then 'High'
            when
                coalesce(ota.open_ticket_count, 0) > 0
                or coalesce(ev.total_stage_fail_count, 0) > 0
                then 'Medium'
            else 'Low'
        end as churn_risk_level
    from players as p
    left join user_ltv as ltv
        on p.user_id = ltv.user_id
    left join user_events as ev
        on p.user_id = ev.user_id
    left join latest_stage_fail as lsf
        on p.user_id = lsf.user_id
    left join open_tickets_agg as ota
        on p.user_id = ota.user_id
    left join latest_open_ticket as lot
        on p.user_id = lot.user_id
)

select
    user_id,
    platform,
    country,
    created_at_jst,
    lifetime_value_jpy,
    total_payment_count,
    total_stage_fail_count,
    last_failed_stage_id,
    last_stage_fail_at_jst,
    last_active_at_jst,
    open_ticket_count,
    latest_open_ticket_category,
    latest_open_ticket_message,
    latest_open_ticket_at_jst,
    churn_risk_level,
    concat(
        'Player ', user_id,
        ' (Platform: ', platform,
        ', Country: ', country,
        ', Risk: ', churn_risk_level,
        ') | LTV: ', cast(lifetime_value_jpy as string), ' JPY',
        ' across ', cast(total_payment_count as string), ' payments',
        ' | Stage Fails: ', cast(total_stage_fail_count as string),
        ' (Latest Failed Stage: ', coalesce(last_failed_stage_id, 'None'), ')',
        ' | Open CS Tickets: ', cast(open_ticket_count as string),
        ' (Category: ', coalesce(latest_open_ticket_category, 'None'),
        ', Message: ', coalesce(latest_open_ticket_message, 'No open tickets'), ')'
    ) as ai_context_summary
from joined
-- Trigger dbt CI and Gemini AI SQL Review
