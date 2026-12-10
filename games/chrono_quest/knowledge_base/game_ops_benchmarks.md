# Chrono Quest LiveOps & Monetization Benchmarks (JP Market)

**[JA / EN Reference]**  
本ドキュメントは『Chrono Quest』（iOS / Android / PC クロスプラットフォームRPG）における日本市場（JST 基準・1 USD = 150 JPY 換算）の標準 KPI ベンチマークを定義します。

## 1. Monetization & Engagement Benchmarks (日次・課金指標基準)
| Metric | Healthy Baseline (平時基準) | Event / Collab Target (イベント目標) | Warning Threshold (警戒ライン) |
| :--- | :--- | :--- | :--- |
| **Daily Paying Rate** (`paying_users / dau`) | `4.0% – 6.0%` | `>= 7.5%` | `< 3.0%` |
| **ARPPU (JPY)** (`arppu_jpy`) | `3,500 – 5,000 JPY` | `>= 5,000 JPY` | `< 3,000 JPY` |
| **Event Day-4+ DAU Retention vs Day-1** | `-8% to -10%` | `>= -8%` | `<= -15%` (虚無期間警報 / Content Lull) |
| **Stage Fail Ratio** (`total_stage_fail_count / total_stage_clear_count`) | `< 0.35` | `< 0.30` | `>= 0.50` (Progression Wall) |
| **High-Risk Open CS Ticket Backlog Rate** | `< 5.0%` | `< 3.0%` | `>= 10.0%` |

## 2. Analytical Guardrails (分析時の基準ルール)
- すべての時刻・日次集計は **JST (`Asia/Tokyo`)** を基準とする（`metric_date_jst`, `*_at_jst`）。
- プレイヤー分析では PII（メールアドレス・ユーザー名・決済カード情報）を参照せず、**`user_id`** のみを使用する。
- 売上・ARPPU・イベント成果を評価する際は、上記ベンチマークおよび日本 App Store セールスランキング（ゲームカテゴリ）の最新動向と照らし合わせて市場ポジションを評価する。
