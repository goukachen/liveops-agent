{{
    config(
        materialized = 'incremental',
        incremental_strategy = 'insert_overwrite',
        on_schema_change = 'fail',
        partition_by = {
            'field': 'event_date_jst',
            'data_type': 'date',
            'granularity': 'day',
        },
        cluster_by = ['game_id', 'event_type', 'user_id'],
    )
}}

with active_users as (
    select user_id
    from {{ ref('stg_users') }}
),

filtered_events as (
    select
        e.game_id,
        e.event_id,
        e.user_id,
        e.event_type,
        e.stage_id,
        e.duration_sec,
        e.event_params,
        e.event_date_jst,
        e.event_timestamp_jst
    from {{ ref('stg_events') }} as e
    where
        exists (
            select 1
            from active_users as u
            where u.user_id = e.user_id
        )
        {% if is_incremental() %}
            and e.event_date_jst >= date_sub(
                coalesce(
                    (select max(existing.event_date_jst) from {{ this }} as existing),
                    date('1970-01-01')
                ),
                interval {{ var('incremental_lookback_days', 3) }} day
            )
        {% endif %}
)

select
    game_id,
    event_id,
    user_id,
    event_type,
    stage_id,
    duration_sec,
    event_params,
    event_date_jst,
    event_timestamp_jst
from filtered_events
