# Chrono Quest Automated LiveOps Insights Log (Human-in-the-Loop)

> **[Governance Notice / 治理说明]**
> 本文件由每日运营巡检 Agent（`ai_demo/daily_report_agent.py`）通过 **GitHub Pull Request** 自动提议追加更新，仅在经过人工审核并合并（Human-in-the-Loop）后正式生效。
> - 仅记录基于 BigQuery 真实数据核验过的历史异动复盘、KPI 规律与 VIP 风险洞察（严禁包含任何 PII 个人敏感信息）。
> - **严格隔离**：Agent 仅允许向本文件末尾追加内容，严禁直接修改或覆盖其他核心 SOP（如 `cs_vip_retention_sop.md`、`event_postmortem_limited_gacha.md`、`liveops_roadmap_next_month.md`）。

---
## [2026-12-01] STG_08 Android強制終了による進行不能離脱パターン（High-risk bug_report）
- **Category**: `anomaly_postmortem`
- **Confidence**: `0.82`
- **Evidence Metrics**: DAU=3, paying_users=2, total_revenue_jpy=12700.0, arppu_jpy=6350.0, total_stage_clear_count=1, total_stage_fail_count=1 (Stage Fail Ratio=1.00), total_cs_ticket_count=3; drill-down: platform=Android, country=JP, last_failed_stage_id=STG_08, latest_open_ticket_category=bug_report, high_risk_users=1, open_tickets=1, ltv_at_risk_jpy=0.0, stage_fails=1; last_stage_fail_at_jst=last_active_at_jst=2026-11-20T11:15:00

Android/JPのSTG_08で強制終了バグにより進行が物理的にブロックされ、失敗時刻と最終アクティブ時刻が一致（2026-11-20T11:15:00）していることから、当該ユーザーは実質離脱状態にある。Stage Fail Ratio=1.00はWarning閾値0.50を大幅超過しており、STG_08はProgression Wall候補としてQA・バランス調整へ正式起票すべき。加えてLTV=0.0とチケット本文の「課金したのに」という申告に不整合があるため、レシート照合で課金実績が判明した場合はVIP+High Risk=P0へ即時格上げする運用を標準化すること。今後はDAUが極小でも、ステージ失敗集中×bug_report×最終アクティブ一致のシグナル複合時は自動的にP1以上で起票するルールをKBに明記する。
## [2099-01-01] 测试异动复盘
- **Category**: `anomaly_postmortem`
- **Confidence**: `0.90`
- **Evidence Metrics**: DAU下降25%, 联系 [MASKED_EMAIL]

限定ガチャ開催4日目から虚無期間（イベントの谷間）に入るため、復刻イベントや追加ミッションの投入を推奨。
## [2026-12-06] STG_12 boss-crash bug drives cross-platform VIP churn risk and CS surge
- **Category**: `anomaly_postmortem`
- **Confidence**: `0.92`
- **Evidence Metrics**: 2026-12-04: DAU 427 (vs 338 on 2026-12-03), total_stage_fail_count 248, total_cs_ticket_count 23 (vs 16 on 2026-12-03). High-risk VIP drill-down: iOS/JP/STG_12/bug_report 17 players, 26 open tickets, LTV 917,380 JPY; Android/JP/STG_12/bug_report 11 players, 15 open tickets, LTV 651,800 JPY; iOS/KR/STG_12/bug_report 3 players, LTV 572,967 JPY; iOS/US/STG_12/bug_report 2 players, LTV 529,595 JPY. Ticket messages cite STG_12 boss Phase 2 crashes after ultimate animation across iOS/Android/PC and JP/KR/US/TW.

A single client-side crash in the STG_12 boss encounter (Phase 2 / post-ultimate animation) is simultaneously hitting high-LTV VIPs across iOS, Android, and PC in JP, KR, US, and TW, concentrating 917,380 JPY of LTV in the iOS/JP/STG_12 cohort alone. This defect correlates with the 2026-12-04 CS ticket spike to 23 and stage fails to 248, and it converts paid-item consumption into progression-blocked churn. Operational guidance: escalate STG_12 crash reproduction to QA as P0, apply VIP concierge compensation within SOP limits, and gate future boss-encounter releases behind cross-platform crash regression tests before event windows.
## [2026-12-08] STG_12 boss-crash drives cross-platform VIP churn risk and CS backlog spike
- **Category**: `anomaly_postmortem`
- **Confidence**: `0.90`
- **Evidence Metrics**: 2026-12-04: DAU 427 (vs 338 on 12-03), CS tickets 23 (vs 16), STG_12 fail rate 0.7273 (40/55), STG_08 0.6486 (24/37), STG_10 0.5357 (15/28); High-risk VIPs with STG_12 bug_report across iOS/Android/PC and JP/KR/US/TW; top LTV examples U00174 (334,749.48 JPY), U00303 (304,214.67 JPY), U01469 (298,591.57 JPY); Android/KR high-risk avg LTV 67,989.58 JPY.

On 2026-12-04, a cross-platform STG_12 boss-crash bug produced a 0.7273 stage fail rate (40/55) and coincided with CS tickets rising to 23 from 16, with multiple high-LTV VIPs filing bug_reports across iOS/Android/PC and JP/KR/US/TW. The concentration of high-value players (e.g., 334,749.48 JPY and 304,214.67 JPY LTV) in the affected cohort elevates churn risk and should trigger P0 QA escalation plus immediate VIP compensation. Future LiveOps should treat stage-level fail-rate spikes above 0.5 combined with bug_report CS surges as an early-warning signal for client-side crash regressions.
## [2026-12-21] STG_12ボス戦クラッシュによる高LTV層の課金控え・ARPPU急落とCS起票急増の複合アノマリー
- **Category**: `anomaly_postmortem`
- **Confidence**: `0.93`
- **Evidence Metrics**: 2026-12-04: DAU 427, paying_users 35, total_revenue_jpy 94,963.88, arppu_jpy 2,713.25, total_stage_fail_count 248, total_cs_ticket_count 23; 2026-12-03: DAU 338, paying_users 18, total_revenue_jpy 105,173.44, arppu_jpy 5,842.97, total_stage_fail_count 196, total_cs_ticket_count 16; STG_12 fail_rate 2026-12-03 0.84 (42/50), 2026-12-04 0.7273 (40/55); High-risk churn iOS/JP bug_report 97 players / 127 open tickets / avg_ltv_jpy 12,927.22, Android/KR bug_report 9 players / avg_ltv_jpy 67,989.58, iOS/KR bug_report 17 players / avg_ltv_jpy 36,309.59; top-LTV high-risk users U00174 (334,749.48 JPY), U00303 (304,214.67 JPY), U01469 (298,591.57 JPY), U00743 (294,200.00 JPY) all reporting STG_12 boss crash bug_report

2026-12-04は課金者数が18名から35名へ増加した一方でARPPUが5,842.97円から2,713.25円へ急落し、総売上も105,173.44円から94,963.88円へ減少した。同時にCS起票が23件へ急増し、STG_12の失敗率が12/03に0.84、12/04に0.7273と高止まり、累計LTV20万円超の高LTV層を含むHigh-riskチケットがSTG_12ボス戦のクラッシュ申告に集中している。高LTV層が課金アイテムやスタミナを消費したまま進行不能に陥り、課金控えと離脱リスクへ直結した複合アノマリーと判断できる。今後は高難度ステージのクライアント安定性を最優先で修正し、障害発生時は高LTV層への個別補償とスタミナ返還を即時実行する運用を標準化すべきである。
