# CS & VIP Player Retention SOP (大R・高離脱リスクプレイヤー対応標準手順書)
# VIP / 高流失风险玩家客服与挽留 SOP

- **Owner**: LiveOps & Customer Support Team
- **Data Scope**: Strictly `user_id`-based (`mart_ai_player_churn_context`); PII (email, username, card info) is never accessed or exposed.

## 1. Player Tiers & Churn Risk Classification (対象区分と対応 SLA)
- **VIP / Big-R (大 R)**: `lifetime_value_jpy >= 10,000 JPY`
- **Mid-R (中 R)**: `3,000 JPY <= lifetime_value_jpy < 10,000 JPY`
- **Risk Levels**: `High` / `Medium` / `Low` (defined in `mart_ai_player_churn_context.churn_risk_level`)

| Segment / Condition | Priority | First Response SLA (初回応答期限) | Resolution Target (解決目標) |
| :--- | :--- | :--- | :--- |
| **VIP (`>= 10,000 JPY`) + `High` Risk / `billing` Ticket** | **P0 (Critical)** | **2 時間以内 (Within 2 hours)** | 6 時間以内 |
| **Non-VIP + `High` Risk (`bug_report` or stage fail wall)** | **P1 (Urgent)** | **6 時間以内 (Within 6 hours)** | 24 時間以内 |
| **`Medium` Risk (Open ticket or stage fail only)** | **P2 (Standard)** | **24 時間以内 (Within 24 hours)** | 48 時間以内 |

## 2. Ticket Category Playbook & Compensation Caps (カテゴリ別対応・補償上限)
1. **課金未反映 / 決済エラー (`billing`)**:
   - Store 決済レシート照合を最優先で実施し、再付与（アイテム/有償石）を即時実行。
   - 遅延・二重決済確認に伴うお詫び補償は **無償クロノストーン 300〜1,000 個** の範囲で CS リーダー決裁にて即時付与可（1,000 個超はプロデューサー承認が必要）。
2. **ガチャ天井・排出確率の疑義 (`gacha_pity` / `billing` / `account`)**:
   - 当該 `user_id` の抽選履歴・天井カウントログを JST 時刻で明示して丁寧に説明。
   - UI 表示誤認やメンテ直後の反映遅延が絡む場合、**無償クロノストーン 300〜600 個**（大 R の不満深刻化時は上限 **1,000 個**）を付与。
3. **クラッシュ・強制終了・通信切断 (`bug_report`)**:
   - 端末 OS (`platform`: iOS / Android / PC) と発生ステージ・再現手順を QA へ即時エスカレーション。
   - 暫定回避策（キャッシュクリア・画質設定変更）の案内とともに、消費スタミナ返還 + **無償クロノストーン 300〜500 個** を補償（大規模障害時は最大 **1,000 個**）。

## 3. Proactive Retention Actions (離脱防止の専属挽留アクション)
- **`last_failed_stage_id` で連続失敗している `High` / `Medium` プレイヤー**:
  - 攻略ヒント（推奨属性・編成アドバイス）付きのゲーム内サポートメールを送付し、育成素材パックまたはレンタルフレンド強化バフを案内。
- **VIP (`lifetime_value_jpy >= 10,000 JPY`) かつ 7 日以上非アクティブ予兆**:
  - 専任 VIP コンシェルジュ窓口から個別お礼・バージョンアップデート先行案内と復帰ログインボーナス（無償石上限 1,000 個枠内）を案内。
