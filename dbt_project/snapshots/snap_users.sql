{% snapshot snap_users %}

{{
    config(
        unique_key = 'user_id',
        strategy = 'check',
        check_cols = ['platform', 'country', 'is_test_account'],
    )
}}

select
    cast('{{ var("game_id", "chrono_quest") }}' as string) as game_id,
    user_id,
    username,
    platform,
    country,
    is_test_account,
    created_at_jst
from {{ ref('stg_users') }}

{% endsnapshot %}
