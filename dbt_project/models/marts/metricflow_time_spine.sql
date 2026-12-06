{{
    config(
        materialized = 'table',
        partition_by = {
            'field': 'date_day',
            'data_type': 'date',
            'granularity': 'day',
        },
    )
}}

with date_spine as (
    select calendar_date as date_day
    from unnest(
        generate_date_array(
            date('2020-01-01'),
            greatest(date('2027-12-31'), current_date('Asia/Tokyo'))
        )
    ) as calendar_date
)

select cast(date_day as date) as date_day
from date_spine
