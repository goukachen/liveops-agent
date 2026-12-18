# Aether Chronicle Automated LiveOps Insights Log (Human-in-the-Loop)

> **[Governance Notice / 治理说明]**
> 本文件由 `aether_chronicle` 每日运营巡检 Agent（`ai_demo/daily_report_agent.py`）通过 **GitHub Pull Request** 自动提议追加更新，仅在经过人工审核并合并（Human-in-the-Loop）后正式生效。
> - 仅记录基于 BigQuery 真实数据核验过的历史异动复盘、KPI 规律与 VIP 风险洞察（严禁包含任何 PII 个人敏感信息）。
> - **严格隔离**：Agent 仅允许向本文件末尾追加内容，严禁直接修改或覆盖其他核心 SOP（如 `cs_vip_retention_sop.md`）或跨租户污染其他游戏知识库。

---
## [2026-12-18] STG_12ボス戦クラッシュ起因のVIP離脱リスクと高難度帯失敗率異常（2026-12-14）
- **Category**: `anomaly_postmortem`
- **Confidence**: `0.88`
- **Evidence Metrics**: 2026-12-14: DAU 125, paying_users 5, total_revenue_jpy 19480.0, arppu_jpy 3896.0, total_stage_clear_count 191, total_stage_fail_count 82, total_cs_ticket_count 7; 2026-12-13: DAU 170, total_revenue_jpy 50779.92; 2026-12-12: DAU 240, total_revenue_jpy 131941.4; STG_12 stage_fail_rate: 2026-12-12 0.6667 (18 fails/27 attempts), 2026-12-13 0.6563 (21/32), 2026-12-14 0.8667 (13/15); STG_10 stage_fail_rate 2026-12-13 0.70, 2026-12-14 0.5714; STG_08 stage_fail_rate 2026-12-12 0.6522, 2026-12-14 0.6000; STG_15 stage_fail_rate 2026-12-14 0.2338 (36 fails/154 attempts); High-risk CS: U00253 LTV 138278.54, U00281 LTV 134900.0, U00147 LTV 134509.12, U00433 LTV 118900.0, U00464 LTV 114700.0, U00328 LTV 88000.0, U00312 LTV 77859.36, U00367 LTV 70700.0, all churn_risk_level High with open bug_report/billing tickets citing STG_12 boss crash/freeze; U00367 ticket opened 2026-11-14, U00307 2026-11-13, U00402 2026-11-25, U00318 2026-11-15, U00149 2026-11-20; ML churn: U00234 LTV 1200.0 churn_critical_probability 0.8722 with open_ticket_count 2; 2026-12-13 DAU 170 below 95% lower bound 174.12 (anomaly_probability 0.977); 2026-12-12 DAU 240 above 95% upper bound 233.61 (anomaly_probability 0.986).

2026-12-14のSTG_12は失敗率0.8667（13失敗/15試行）と3日連続で警戒水準を大幅超過し、TIER_S層8名を含むHigh-riskチケットの多くがボス戦Phase2の暗転・強制終了・フレームレート低下を報告していることから、難易度要因ではなくクライアントクラッシュ／演出起因の進行不能が主因と判断される。同時期にDAUは240→170→125と急落し、12-13は予測95%下限174.12を下回る下方アノマリー、12-12は上限233.61超の上方アノマリーと振れており、イベントの谷間（凪期間）入りによる課金控え・離脱にクラッシュ不具合が拍車をかけた複合要因とみられる。今後はSTG_12クラッシュ修正を次期レイド実装の前提条件とし、TIER_Sへの2時間以内一次回答・スタミナ／挑戦鍵返還・星晶石補償を即時実行するとともに、1か月以上滞留しているチケットの再割当てと、非アクティブ3日目起点の復帰支援ボーナス配信を標準運用として定着させるべきである。
