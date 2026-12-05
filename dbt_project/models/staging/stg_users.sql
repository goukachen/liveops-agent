{{
    config(
        materialized = 'view',
    )
}}

with source as (
    select
        user_id,
        username,
        platform,
        country,
        is_test_account,
        created_at_utc
    from {{ source('raw_game_ops', 'raw_users') }}
),

cleaned as (
    select
        trim(user_id) as user_id,
        trim(username) as username,
        trim(platform) as platform,
        upper(trim(country)) as country,
        coalesce(is_test_account, false) as is_test_account,
        datetime(created_at_utc, 'Asia/Tokyo') as created_at_jst
    from source
    where
        coalesce(is_test_account, false) = false
        and trim(platform) in ('iOS', 'Android', 'PC')
)

select
    user_id,
    username,
    platform,
    country,
    is_test_account,
    created_at_jst
from cleaned
