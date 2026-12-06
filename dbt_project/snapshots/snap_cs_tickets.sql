{% snapshot snap_cs_tickets %}

{{
    config(
        unique_key = 'ticket_id',
        strategy = 'check',
        check_cols = ['ticket_category', 'ticket_status', 'ticket_message'],
    )
}}

select
    cast('{{ var("game_id", "chrono_quest") }}' as string) as game_id,
    ticket_id,
    user_id,
    ticket_category,
    ticket_status,
    ticket_message,
    created_at_jst
from {{ ref('stg_cs_tickets') }}

{% endsnapshot %}
