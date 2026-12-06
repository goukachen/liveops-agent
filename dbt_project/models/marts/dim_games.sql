{{
    config(
        materialized = 'table',
    )
}}

with source as (
    select
        game_id,
        display_name,
        region,
        enabled,
        github_environment,
        base_currency,
        timezone
    from {{ ref('dim_games_seed') }}
),

standardized as (
    select
        lower(trim(game_id)) as game_id,
        trim(display_name) as display_name,
        lower(trim(region)) as region,
        coalesce(cast(enabled as bool), false) as is_enabled,
        lower(trim(github_environment)) as github_environment,
        upper(trim(base_currency)) as base_currency,
        trim(timezone) as timezone
    from source
    where nullif(trim(game_id), '') is not null
)

select
    game_id,
    display_name,
    region,
    is_enabled,
    github_environment,
    base_currency,
    timezone
from standardized
