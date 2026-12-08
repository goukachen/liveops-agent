# Aether Chronicle CS & VIP Player Retention SOP (大R・高離脱リスクプレイヤー対応標準手順書)
# Aether Chronicle VIP / 高流失风险玩家客服与挽留 SOP

- **Owner**: Aether Chronicle LiveOps & Customer Support Team
- **Data Scope**: Strictly `user_id`-based (`mart_ai_player_churn_context`); PII (email, username, card info) is never accessed or exposed.

## 1. Player Tiers & Churn Risk Classification (対象区分と対応 SLA)
- **`AETHER_VIP_TIER_S` (最上位 VIP / 超大 R)**: `lifetime_value_jpy >= 50,000 JPY`
- **`AETHER_VIP_TIER_A` (上位 VIP / 大 R)**: `15,000 JPY <= lifetime_value_jpy < 50,000 JPY`
- **Mid-R (中 R)**: `4,800 JPY <= lifetime_value_jpy < 15,000 JPY`
- **Risk Levels**: `High` / `Medium` / `Low` (defined in `mart_ai_player_churn_context.churn_risk_level`)

| Segment / Condition | Priority | First Response SLA (初回応答期限) | Resolution Target (解決目標) |
| :--- | :--- | :--- | :--- |
| **`AETHER_VIP_TIER_S` (`>= 50,000 JPY`) + `High` Risk / `billing` Ticket** | **P0 (Critical)** | **2 小时 SLA（2 時間以内 / Within 2 hours）** | 4 時間以内 |
| **`AETHER_VIP_TIER_A` (`>= 15,000 JPY`) + `High` Risk / `bug_report`** | **P1 (Urgent)** | **4 時間以内 (Within 4 hours)** | 12 時間以内 |
| **Non-VIP + `High` Risk (`RAID_03` / `RAID_05` / `ABYSS_07` fail wall)** | **P1 (Urgent)** | **6 時間以内 (Within 6 hours)** | 24 時間以内 |
| **`Medium` Risk (Open ticket or stage fail only)** | **P2 (Standard)** | **24 時間以内 (Within 24 hours)** | 48 時間以内 |

## 2. Ticket Category Playbook & Compensation Caps (カテゴリ別対応・補償上限)
1. **課金未反映 / 二重決済エラー (`billing`)**:
   - Store 決済レシート照合を最優先で実施し、有償 **星晶石**・限定パックの再付与を即時実行。
   - 遅延・二重決済確認に伴うお詫び補償は、一般層 **無償星晶石 500〜1,500 個**、`AETHER_VIP_TIER_S` には **星晶石 5,000 上限** 内で CS リード決裁により即時付与可（5,000 個超はタイトルプロデューサー承認が必要）。
2. **限定武器・キャラガチャ天井 / 排出確率の疑義 (`gacha_pity` / `account`)**:
   - 当該 `user_id` の抽選履歴・天井カウントログを JST 時刻で明示して丁寧に回答。
   - UI 表示誤認やメンテナンス直後の反映遅延が絡む場合、**無償星晶石 500〜2,000 個**（`AETHER_VIP_TIER_S` 重大不満時は **星晶石 5,000 上限** まで）を付与。
3. **クラッシュ・レイド通信切断 (`bug_report` — `RAID_03` / `RAID_05` / `ABYSS_07`)**:
   - 端末 OS (`platform`: iOS / Android / PC)、発生ステージ（`RAID_03` / `RAID_05` / `ABYSS_07`）、フレームレート/画質設定を QA へ即時エスカレーション。
   - レイド挑戦鍵・消費スタミナの全額返還に加え、**無償星晶石 500〜1,500 個** を補償（大規模障害または `AETHER_VIP_TIER_S` 対象時は最大 **星晶石 5,000 上限**）。

## 3. Proactive Retention Actions (離脱防止の専属挽留アクション)
- **`RAID_03` / `RAID_05` / `ABYSS_07` で連続失敗している `High` / `Medium` プレイヤー**:
  - 推奨属性・回避タイミング・推奨戦力ガイド付きのゲーム内サポートメールを送付し、育成強化素材パッケージを案内。
- **`AETHER_VIP_TIER_S` (`lifetime_value_jpy >= 50,000 JPY`) かつ 5 日以上非アクティブ予兆**:
  - 専任 VIP コンシェルジュ窓口から個別お礼・次期レイドボス先行情報と復帰支援ボーナス（無償 **星晶石 5,000 上限** 枠内）を案内。
