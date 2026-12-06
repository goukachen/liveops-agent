{{
    config(
        materialized = 'table',
        cluster_by = ['churn_risk_level', 'platform'],
    )
}}

with players as (
    -- Exclude username and any other PII fields from AI-facing marts.
    select
        cast(user_id as string) as user_id,
        cast('{{ var("game_id", "chrono_quest") }}' as string) as game_id,
        cast(platform as string) as platform,
        cast(country as string) as country,
        cast(created_at_jst as datetime) as created_at_jst
    from {{ ref('stg_users') }}
),

user_ltv as (
    select
        user_id,
        cast(sum(amount_jpy) as numeric) as lifetime_value_jpy,
        cast(count(*) as int64) as total_payment_count
    from {{ ref('stg_payments') }}
    group by user_id
),

user_events as (
    select
        user_id,
        cast(countif(event_type = 'stage_fail') as int64) as total_stage_fail_count,
        cast(max(event_timestamp_jst) as datetime) as last_active_at_jst
    from {{ ref('stg_events') }}
    group by user_id
),

latest_stage_fail as (
    select
        user_id,
        cast(stage_id as string) as last_failed_stage_id,
        cast(event_timestamp_jst as datetime) as last_stage_fail_at_jst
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
        cast(count(*) as int64) as open_ticket_count
    from {{ ref('stg_cs_tickets') }}
    where ticket_status in ('open', 'in_progress')
    group by user_id
),

latest_open_ticket as (
    select
        user_id,
        cast(ticket_category as string) as latest_open_ticket_category,
        cast(ticket_message as string) as latest_open_ticket_message,
        cast(created_at_jst as datetime) as latest_open_ticket_at_jst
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
        p.game_id,
        p.platform,
        p.country,
        p.created_at_jst,
        cast(coalesce(ltv.lifetime_value_jpy, 0) as numeric) as lifetime_value_jpy,
        cast(coalesce(ltv.total_payment_count, 0) as int64) as total_payment_count,
        cast(coalesce(ev.total_stage_fail_count, 0) as int64) as total_stage_fail_count,
        cast(lsf.last_failed_stage_id as string) as last_failed_stage_id,
        cast(lsf.last_stage_fail_at_jst as datetime) as last_stage_fail_at_jst,
        cast(ev.last_active_at_jst as datetime) as last_active_at_jst,
        cast(coalesce(ota.open_ticket_count, 0) as int64) as open_ticket_count,
        cast(lot.latest_open_ticket_category as string) as latest_open_ticket_category,
        cast(lot.latest_open_ticket_message as string) as latest_open_ticket_message,
        cast(lot.latest_open_ticket_at_jst as datetime) as latest_open_ticket_at_jst,
        cast(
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
            end as string
        ) as churn_risk_level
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
    cast(user_id as string) as user_id,
    cast(game_id as string) as game_id,
    cast(platform as string) as platform,
    cast(country as string) as country,
    cast(created_at_jst as datetime) as created_at_jst,
    cast(lifetime_value_jpy as numeric) as lifetime_value_jpy,
    cast(total_payment_count as int64) as total_payment_count,
    cast(total_stage_fail_count as int64) as total_stage_fail_count,
    cast(last_failed_stage_id as string) as last_failed_stage_id,
    cast(last_stage_fail_at_jst as datetime) as last_stage_fail_at_jst,
    cast(last_active_at_jst as datetime) as last_active_at_jst,
    cast(open_ticket_count as int64) as open_ticket_count,
    cast(latest_open_ticket_category as string) as latest_open_ticket_category,
    cast(latest_open_ticket_message as string) as latest_open_ticket_message,
    cast(latest_open_ticket_at_jst as datetime) as latest_open_ticket_at_jst,
    cast(churn_risk_level as string) as churn_risk_level,
    cast(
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
        ) as string
    ) as ai_context_summary
from joined
