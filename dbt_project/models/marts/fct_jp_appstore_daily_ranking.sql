{{
    config(
        materialized = 'table',
        partition_by = {
            'field': 'ranking_date_jst',
            'data_type': 'date',
            'granularity': 'day',
        },
        cluster_by = ['app_id', 'rank'],
    )
}}

with staged as (
    select
        ranking_record_id,
        ranking_date_jst,
        rank,
        app_id,
        app_name,
        publisher,
        category,
        ingested_at_jst
    from {{ ref('stg_jp_appstore_ranking') }}
),

date_spine as (
    select
        ranking_date_jst,
        lag(ranking_date_jst) over (order by ranking_date_jst) as prev_ranking_date_jst
    from (
        select distinct ranking_date_jst
        from staged
    )
),

ranked_with_baseline as (
    select
        curr.ranking_record_id,
        curr.ranking_date_jst,
        ds.prev_ranking_date_jst,
        (ds.prev_ranking_date_jst is not null) as has_prev_day_baseline,
        curr.rank,
        curr.app_id,
        curr.app_name,
        curr.publisher,
        curr.category,
        case
            when ds.prev_ranking_date_jst is null then cast(null as int64)
            else prev.rank
        end as prev_day_rank,
        case
            when ds.prev_ranking_date_jst is null or prev.rank is null then cast(null as int64)
            else prev.rank - curr.rank
        end as rank_delta,
        case
            when ds.prev_ranking_date_jst is null then false
            else prev.rank is null
        end as is_new_entry,
        case
            when ds.prev_ranking_date_jst is null then false
            else curr.rank <= 5 and (prev.rank is null or (prev.rank - curr.rank) >= 3)
        end as is_top5_mover,
        curr.ingested_at_jst
    from staged as curr
    inner join date_spine as ds
        on curr.ranking_date_jst = ds.ranking_date_jst
    left join staged as prev
        on
            curr.app_id = prev.app_id
            and ds.prev_ranking_date_jst = prev.ranking_date_jst
)

select
    ranking_record_id,
    ranking_date_jst,
    prev_ranking_date_jst,
    has_prev_day_baseline,
    rank,
    app_id,
    app_name,
    publisher,
    category,
    prev_day_rank,
    rank_delta,
    is_new_entry,
    is_top5_mover,
    ingested_at_jst
from ranked_with_baseline
