# Aether Chronicle LiveOps & Monetization Benchmarks (JP Market)

**[JA / EN / CN Reference]**
本ドキュメントは『Aether Chronicle』（iOS / Android / PC クロスプラットフォーム・アクションRPG）における日本市場（JST 基準・基準通貨 JPY・`dim_fx_rates` 動的換算）の標準 KPI ベンチマークを定義します。

## 1. Monetization & Engagement Benchmarks (日次・課金指標基準)
| Metric | Healthy Baseline (平時基準) | Event / Raid Season Target (イベント目標) | Warning Threshold (警戒ライン) |
| :--- | :--- | :--- | :--- |
| **Daily Paying Rate** (`paying_users / dau`) | `5.5% – 7.5%` | `>= 9.0%` | `< 4.0%` |
| **ARPPU (JPY)** (`arppu_jpy`) | `4,800 – 6,500 JPY` | `>= 7,000 JPY` | `< 3,800 JPY` |
| **Day-over-Day DAU Drop Alert** | `> -6%` | `>= -4%` | `<= -12%` (`dau_drop_pct: 12.0`) |
| **Day-over-Day Revenue Drop Alert** | `> -10%` | `>= -5%` | `<= -18%` (`revenue_drop_pct: 18.0`) |
| **Focus Stage Fail Ratio** (`RAID_03` / `RAID_05` / `ABYSS_07`) | `< 0.30` | `< 0.25` | `>= 0.45` (`stage_fail_rate_warn: 0.45`) |
| **Churn Critical Probability** | `< 0.40` | `< 0.35` | `>= 0.70` (`churn_critical_probability: 0.70`) |
| **High-Risk Open CS Ticket Backlog Rate** | `< 4.0%` | `< 2.5%` | `>= 8.0%` |

## 2. Game Economy & Focus Content Notes (ゲーム内通貨・重点コンテンツ基準)
- **Premium Currency (有償・無償課金通貨)**: **星晶石**（ガチャ・スタミナ回復・レイド挑戦権に使用）。
- **Focus Progression Walls (重点監視ステージ)**:
  - `RAID_03`: 序盤マルチレイド関門（回線切断・マッチング失敗率の監視対象）。
  - `RAID_05`: 中盤高難度レイド（パーティ全滅・装備強化不足による離脱検知対象）。
  - `ABYSS_07`: エンドコンテンツ深淵階層（廃課金・VIP 層のフレーム落ち/クラッシュ監視対象）。

## 3. Analytical Guardrails (分析時の基準ルール)
- すべての時刻・日次集計は **JST (`Asia/Tokyo`)** を基準とする（`metric_date_jst`, `*_at_jst`）。
- プレイヤー分析では PII（メールアドレス・ユーザー名・決済カード情報）を参照せず、**`user_id`** のみを使用する。
- 売上・ARPPU・競合動向を評価する際は、上記ベンチマークおよび日本 App Store セールスランキングのアクションRPG・二次元競合タイトル動向と照合して評価する。
