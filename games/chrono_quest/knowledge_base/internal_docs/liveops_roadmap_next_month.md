# LiveOps & Version Roadmap Memo (Next Month)
# 来月バージョン・イベント運営ロードマップ（予定表）

- **Planning Horizon**: Next 4 Weeks (JST `Asia/Tokyo`)
- **Primary Objective**: Sustain monetization momentum while eliminating progression churn and VIP CS backlogs.

## 1. Upcoming Schedule (来月イベント・アップデート予定)
1. **Week 1 (来週): 人気限定ガチャ復刻 (Limited Rerun Gacha)**
   - 前回好評だった **3,000 JPY「確定 SSR 福袋」** を同時復刻販売し、中課金（中 R）層の課金転換率底上げを狙う。
   - 前回の振り返り（`event_postmortem_limited_gacha.md`）を受け、**Day 4（4日目）に専用チャレンジクエストと追加ミッションを解禁**して虚無期間（イベントの谷間）の DAU 急落（前回 -18%）を回避する。
2. **Week 2–3 (月中旬): 大型 IP コラボレーション (IP Collab Event)**
   - 新規・復帰ユーザー獲得を主目的とした 14 日間の大型コラボイベント。
   - App Store セールスランキング Top 10 圏内復帰を目指し、開催初動 48 時間以内のサーバー負荷監視と即時自動補償（30 分以内）体制を敷く。
3. **Week 4 (月末): バランス調整＆クライアント安定化パッチ**
   - `mart_ai_player_churn_context` で `last_failed_stage_id` が集中する高難度ステージの難易度緩和を実施。
   - `bug_report` で報告の多い iOS / Android 端末向けメモリクラッシュ修正パッチを配信。

## 2. Quarterly Core KPI Targets (今四半期コア KPI 目標)
- **ARPPU 維持**: 全期間を通じて **`arppu_jpy >= 5,000 JPY`** を維持する（コラボ期間目標 `>= 5,500 JPY`）。
- **高リスク CS チケット滞留圧縮**: `High` リスク層の未解決チケット滞留率を **5% 未満** に圧縮し、大 R プレイヤー（`>= 10,000 JPY`）の **2 時間以内初回応答 SLA 達成率 100%** を維持する。
- **虚無期間（イベントの谷間）の DAU 防衛**: イベント Day 4〜Day 7 の DAU 下落幅を前回 -18% から **-8% 以内** に抑制する。
