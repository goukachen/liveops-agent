-- Singular data quality test: ML churn probability must stay within [0.0, 1.0] and never be NULL.
select
    user_id,
    as_of_date_jst,
    ml_risk_tier,
    churn_probability,
    model_version
from {{ source('analytics_marts_ml', 'mart_ml_player_churn_scores') }}
where
    churn_probability is null
    or churn_probability < 0.0
    or churn_probability > 1.0
