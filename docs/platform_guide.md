# LiveOps Agent 平台完全指南（中文通俗版）

> **适合谁看？**  
> - **游戏运营 / 产品经理 / 数据分析师**：看 **第 1～6 章 + 第 9 章**，5 分钟就能看懂怎么登录、怎么接入自己的游戏、怎么防 AI 瞎编讨好你、怎么看看板和控制费用（若仅需面向管理层/业务团队的纯业务场景说明，请直接阅读 [`docs/business_overview_zh.md`](business_overview_zh.md) 或日文版 [`docs/business_overview_ja.md`](business_overview_ja.md)）。  
> - **数据工程师 / 运维 / 管理员**：再看 **第 7～8 章**，10 分钟摸清 4 层 BigQuery 数仓、dbt 质量门禁、独立只读 MCP 工具箱、安全红线和 6 条自动化流水线。

---

## 1. 一句话看懂 LiveOps Agent

**LiveOps Agent 是一个专门给多款手游运营团队用的「自带查数能力、有数据纪律、不会乱花钱、也不会顺着你瞎编」的 AI 运营助手与云原生数据底座。**

你可以把它想象成一位 **既懂 BigQuery SQL、又背熟了公司历史活动复盘和客服 SOP、而且说话非常实事求是** 的资深运营分析师：

| 对比维度 | 普通聊天 AI（如网页版 ChatGPT 套壳） | LiveOps Agent 平台 |
| :--- | :--- | :--- |
| **数据从哪来** | 靠你手动复制粘贴表格，或者它自己编数字 | 直连已清洗、过质量门禁的 **BigQuery 数仓** 与 **日本 App Store Top 20 榜单** |
| **口径一不一致** | 同一个 ARPPU 每次算出来的公式可能都不一样 | 统一从 **dbt 语义指标层（8 个标准 KPI 公式）** 取数，全团队口径唯一 |
| **会不会顺着你瞎说** | 你问“是不是这次活动太烂了？”，它往往附和“是的” | **反谄媚护栏**：先查真数据独立验证，有反证直接说出来，缺数据就直说 `データ不足のため断定できません` |
| **安不安全 / 会不会泄密** | 整表上传有泄露玩家隐私风险 | **零 PII 出库**（只有 `user_id`、邮箱/卡号自动打码），只读 SQL 封顶 **100 MB**，遇到删库指令直接熔断 |
| **多款游戏怎么管** | 数据、文档混在一个聊天框里容易串味 | **游戏级物理/逻辑隔离**：内置双游戏独立 GCP 项目，还支持弹窗自助接新游戏或纯文档模式 |
| **账单会不会失控** | 没人限制调用次数和查询量 | **单次查询 100 MB 上限 + 每日提问配额 + 平台预算熔断 + 7 日成本排行** |

---

## 2. 全景架构图（大白话版）

下面这张图用最通俗的方式串起了数据从「产生」到「变成运营结论」的完整链路：

```mermaid
flowchart LR
    subgraph SRC["1. 数据源（游戏内外）"]
        GDATA["游戏内日志 / 付费流水 / 客服工单"]
        APPSTORE["日本 App Store Top 20 畅销榜"]
        KB["各游戏专属文档 (KPI 基线 / 复盘 / SOP)"]
    end

    subgraph DWH["2. 云端数仓与预测大脑 (BigQuery, 东京区)"]
        LAYERS["4 层 dbt 数仓 (Raw -> Staging -> Int -> Marts)"]
        SEM["统一 KPI 词典 (dbt 语义层: 8 大指标)"]
        BQML["预测引擎 (BigQuery ML: 7日流失 / KPI 预测)"]
        GATE["自动体检门禁 (206 条 dbt 数据质量测试)"]
    end

    subgraph TOOLBOX["3. 受控工具箱 (只读不写 + 100MB 限额)"]
        MCP["独立只读 MCP Server (6 个工具 + 3 类非敏感资源)"]
    end

    subgraph BRAIN["4. 受控 ReAct AI 思考引擎"]
        AGENT["多步查数 + 反谄媚校验 + PII 自动打码"]
        LLM["多厂商大模型 (Gemini / DeepSeek / OpenAI / OpenRouter / Custom)"]
        MEM["记忆与附件 (支持图片/PDF/CSV/文档 + 长期经验沉淀)"]
    end

    subgraph OUT["5. 你每天看到的地方"]
        UI["网页控制台 (极简用户版 / 完整开发者版)"]
        DAILY["每天 09:00 JST 自动巡检日报 + 群告警 + 知识库 PR"]
        EXT["外部 AI 工具直连 (Claude Code / Cursor)"]
    end

    GDATA --> LAYERS
    APPSTORE --> LAYERS
    LAYERS --> GATE
    LAYERS --> SEM
    LAYERS --> BQML
    LAYERS --> MCP
    SEM --> MCP
    BQML --> MCP
    KB --> AGENT
    MCP --> AGENT
    AGENT <--> LLM
    MEM <--> AGENT
    AGENT --> UI
    MCP -.->|"stdio / HTTP"| EXT
    LAYERS --> DAILY
    BQML --> DAILY
```

**三秒钟抓重点**：
1. **数据先体检、再上桌**：脏数据（负金额、测试号、异常排名）会被 206 条 dbt 测试拦在门口，不会流到看板和 AI 眼前。
2. **AI 只能拿「受控只读工具」查数**：AI 不能删表、不能改数据、不能查别的项目、每次提问最多扫 100 MB。
3. **同一个工具箱多端复用**：不仅网页端 Copilot 在用，连 Claude Code / Cursor 也能通过标准 MCP 协议安全接入。

---

## 3. 两大核心模式：极简用户版 vs 管理员/开发者版（`APP_EDITION`）

为了不让业务同事打开界面就被一堆 `SQL`、`Token`、`GCP Project` 术语吓到，V2 引入了 **双视图模式**，通过环境变量 `APP_EDITION` 控制（默认 `auto`）：

| 对比项 | 极简用户版（`user`） | 管理员 / 开发者版（`developer`） |
| :--- | :--- | :--- |
| **谁默认看到** | 开启 Google OIDC 后，普通业务/运营用户默认进入 | 开启 OIDC 后 `ADMIN_EMAILS` 管理员默认进入（关闭 OIDC 时保持开发者版以兼容离线测试） |
| **顶部导航 Tab** | 只保留 **`ダッシュボード`（看板）** + **`AI コパイロット`（问答助手）** | 额外多出 **`運用・FinOps`**（成本监控、安全与指标词典、长期记忆管理） |
| **左侧边栏** | 清爽简洁：只看游戏切换、对话历史与账号信息 | 额外展示模型切换、ReAct/高速 SQL 模式、`Tool Backend`、GCP 项目等调试卡片 |
| **AI 回答区** | 只展示**干净的纯日语业务结论**（默认隐藏 SQL / Tool Trace / Token 脚注） | 额外可展开 `エージェント思考・ツール実行ログ`、原始数据表与 `Trace ID / Tokens` |
| **一键体验用户视角** | — | 管理员侧边栏提供 **`ユーザー版プレビュー`** 开关，点一下就能预览普通用户看到的画面 |

> **小贴士**：`APP_EDITION` 共有 3 个取值：`auto`（自动按身份判断，生产推荐）、`user`（全员强制极简版）、`developer`（全员强制开发者版）。

![LiveOps Agent 浅色扁平风经营看板：KPI 卡片、7日 BQML 预测区间与重点关卡失败率](images/v2_dashboard.png)

---

## 4. 怎么把你的游戏接进来？（三种接入方式对比）

不管你是「只有几份复盘文档的新项目」，还是「已经有独立 BigQuery 数据的成熟手游」，都能找到最适合的接入方式：

| 对比维度 | 方式 1：弹窗自助 **BYOC**（连接自己的 BigQuery） | 方式 2：**纯文档模式（KB-only）** | 方式 3：企业级独立 GCP 项目标准接入 |
| :--- | :--- | :--- | :--- |
| **适合谁** | 已有 BigQuery 数仓、想 5 分钟快速接进来的团队 | 没有 BigQuery 或不想连数据库，只想做文档问答 | 要长期正式托管、配全套 CI/CD 和每日自动巡检的项目 |
| **操作难度** | ⭐ 简单（网页弹窗 3 步搞定，**零代码**） | ⭐ 最简单（上传 `.md` / `.txt` 即可开聊） | ⭐⭐⭐ 工程向（复制 Terraform 模板 + 跑 5 步清单） |
| **入口在哪** | 左侧栏点击接入 → 原生 `@st.dialog` 弹窗 | 同左，Step 2 选 `ナレッジベース専用モード` | 参考 [`docs/multi_game_onboarding.md`](multi_game_onboarding.md) 路线 A |
| **查不查 BigQuery** | 查（需要给运行账号开只读权限） | **0 次 BigQuery 查询**（彻底不连库） | 查（独立 GCP 项目 + 独立最小权限 SA） |
| **数据隔离** | 按账号 `uid_<哈希>` 管理 `owner` / 只读 `member` | 按账号与租户目录严格隔离 | **整套 GCP 项目物理隔离**（目前 `chrono_quest` 与 `aether_chronicle` 均为此模式） |

### 4.1 BYOC 模式下的贴心设计：可选 BQML 预测开关

在弹窗式 BYOC 里，BigQuery ML（7 日流失预测 & 7 日 KPI 预测）是一个**可以自由开关的选项（`enable_bqml`）**：

- **关闭时**：看板和 Copilot **完全跳过** `mart_ml_*` 预测表查询，界面不渲染预测卡片，帮你直接省下 BigQuery 扫描费用。
- **开启但目标项目还没有 ML 表时**：看板不会直接报错崩溃，而是弹出清晰的黄色警告（**提前说明会产生 BQML 训练/存储费用**），并给你两条合规路径自由选择：
  - **路径 A（一键后台训练）**：如果你同意费用并愿意授予写权限，勾选确认后，系统会在**后台线程**自动调用 `scripts/train_and_score_bqml.py` 完成训练打分（切 Tab 也不中断）。如果缺少写入权限（`403`），页面会直接给你复制一条精确的 `roles/bigquery.dataEditor` 数据集授权命令。
  - **路径 B（纯只读合规用户）**：如果你所在的公司规定线上 AI 账号**绝对不能有写权限**，直接展开折叠区，一键复制已自动替换好 `project_id` 的纯 BigQuery ML SQL，点直达链接去 BigQuery Console 手动审阅并执行即可。

> **安全防呆机制**：开启 Google OIDC 后，非管理员在 BYOC `BigQuery 接続モード` 下**必须显式填写自己的 GCP Project ID**，系统严禁悄悄回退到平台宿主项目，防止误查其他游戏数据。

![普通用户视角下的多租户隔离与 BYOC / 纯知识库接入向导](images/v2_byoc_onboarding.png)

---

## 5. 日常怎么用 Copilot？（反谄媚 + 多模态 + 长期记忆）

### 5.1 为什么说「反谄媚（Anti-Sycophancy）」很实用？

普通 AI 有个通病：很喜欢顺着你的情绪说话，容易加重运营判断的**确认偏误（Confirmation Bias）**。LiveOps Agent 在系统底层加了硬性「说真话」规则（并锁定分析推理温度 `temperature <= 0.2`）：

- **场景举例**：你带预设偏见问——*“昨天限定卡池把 DAU 搞崩了吧？是不是玩家讨厌这个主题？”*
- **LiveOps Agent 的做法**：
  1. 先用工具核验真实的 `fct_daily_kpi_summary`、关卡数据与过往复盘知识库；
  2. 如果数据发现昨天 DAU 其实涨了 3%，或下跌只发生在某一个报错关卡，它会礼貌但明确地**反驳错误前提**；
  3. 强制按**双面结构**输出：
     - **「根拠データ」（支持证据）**：列出真实指标、日期、工具查询结果或引用文档；
     - **「反証・注意点・データ制約」（反证、风险与数据局限）**：主动提醒可能的其他解释、样本量限制或尚未排除的因素；
  4. 如果手头数据不足以支撑因果判断，它**绝不编故事**，而是明确回复：**`データ不足のため断定できません`**（因数据不足，无法下定论）。

![AI コパイロット反谄媚实测：直接反驳错误假设并给出 mart_ml_kpi_forecast 实证数据](images/v2_copilot_anti_sycophancy.png)

### 5.2 支持上传哪些附件？（注意与知识库上传的区别）

- **Copilot 对话临时附件**（[`ai_demo/attachment_parser.py`](../ai_demo/attachment_parser.py)）：
  - **图片**：`.png`、`.jpg`、`.jpeg`、`.webp`（比如报错截图、活动宣传图、BI 图表截图）
  - **文档与表格**：`.pdf`（最多 30 页）、`.csv`（预览前 50 行）、`.txt`、`.md`（文本上限 12,000 字符）
  - **安全限制**：每条消息最多 **3 个附件**，单个文件上限 **10 MB**，解析后会自动过一遍 **PII 脱敏**。
- **BYOC Step 3 租户知识库上传**（[`ai_demo/onboarding_view.py`](../ai_demo/onboarding_view.py)）：
  - 目前支持 **`.md` / `.txt`** 格式（用来存放长期复盘、SOP 与 KPI 基线）。

### 5.3 后台异步执行 + 双层长期记忆

- **切 Tab 不打断**：在 Copilot 发起分析后，任务会在**后台有界线程池**（[`ai_demo/background_jobs.py`](../ai_demo/background_jobs.py)）中继续跑，你可以放心切去看看板，每 2 秒局部刷新进度，完成自动回填；提交瞬间就会先保存你的提问，中断也能一键重试。
- **双层记忆**：
  - **会话记忆**：每段对话自动保存（云端存 GCS `AI_WORKSPACE_BUCKET`，本地存 `./local_ai_workspace`）；
  - **蒸馏长期记忆**：对话结束后，你可以点击提取高置信度（`confidence >= 0.80`）的运营经验，去掉 PII 后沉淀到长期记忆库，下次分析自动参考。

---

## 6. 大模型与成本控制（多厂商 BYOK + FinOps 熔断）

### 6.1 支持哪些大模型？（平台托管 + 自带 Key）

V2 在 [`ai_demo/text_to_sql_demo.py`](../ai_demo/text_to_sql_demo.py) 中统一管理 **5 种接入方式**（`LLM_PROVIDER_REGISTRY`）：

| Provider 标识 | 协议类型 | 默认端点 / 模型示例 | 说明 |
| :--- | :--- | :--- | :--- |
| **`gemini`** | Google 原生 SDK | 默认 `gemini-3.8-flash` | 平台主力默认，支持视觉/多模态与快速工具调用 |
| **`deepseek`** | OpenAI-Compatible | `https://api.deepseek.com` / `deepseek-chat` | 平台默认故障备用（503/429 自动降级） |
| **`openai`** | OpenAI-Compatible | `https://api.openai.com/v1` / `gpt-4o-mini` | 配置 `OPENAI_API_KEY` 或自带 BYOK 即可使用 |
| **`openrouter`** | OpenAI-Compatible | `https://openrouter.ai/api/v1` / `openai/gpt-4o-mini` | 可通过统一网关接入 Claude 等更多第三方模型 |
| **`custom`** | OpenAI-Compatible | 用户自填公网 `https://` 端点与模型名 | 兼容任何符合 OpenAI 协议的企业私有代理或聚合网关 |

> **小提示**：在界面里，默认只显示**服务端已经配好 Key 的厂商**，避免用户选到一个没配 Key 的模型后报错。

### 6.2 BYOK（自带 API Key）：为什么绝对不偷存你的密钥？

当你想用自己的模型配额时，可以在会话里临时输入 BYOK 密钥（由 `LlmByokConfig` 承载）：

- **只存当前浏览器会话内存（`st.session_state`）**：`api_key` 字段设置了 `repr=False`，**绝不写入本地磁盘、绝不上传 GCS、绝不打印进日志**，切换角色或关闭会话即清空。
- **绝不偷扣平台钱**：当你启用 BYOK 时，如果自己的 Key 报错或超额，系统**不会静默回退到平台托管 Key**。
- **硬核防 SSRF 保护（`_SafeLlmHttpTransport`）**：当你填写自定义 `base_url` 时，系统强制执行：
  1. 只允许 `https://` 协议，拒绝内嵌密码、`query` 或 `fragment`；
  2. 解析 DNS 后拒绝一切回环地址（`127.0.0.1`）、私网内网段、链路本地与云元数据 IP（`169.254.169.254`）；
  3. **固定已校验的公网 IP** 发起 TLS 连接（防 DNS 重绑定攻击）；
  4. 强制关闭自动跳转（`follow_redirects=False`），拦截所有 `3xx` 重定向。

### 6.3 怎么防止账单爆炸？（每日配额 + 预算熔断 + 7 日排行）

管理员可以通过两个环境变量给「**平台托管 Key**」装上保险丝（[`ai_demo/observability.py`](../ai_demo/observability.py)）：

| 环境变量 / Terraform 变量 | 作用 | 示例值 | 触发熔断后会发生什么 |
| :--- | :--- | :--- | :--- |
| `DAILY_USER_QUERY_LIMIT` / `daily_user_query_limit` | 单个用户每天最多用平台托管 Key 提问几次 | `30`（`0`=不限） | 友好提示“今日已达上限，明日重置或可临时使用自己的 BYOK Key” |
| `DAILY_PLATFORM_LLM_BUDGET_USD` / `daily_platform_llm_budget_usd` | 平台每天所有托管调用的总预算上限（美元） | `5.0`（`0`=不限） | 保护平台总账单不再扣费，同样引导切换 BYOK 或次日恢复 |

同时，在**开发者版 → `運用・FinOps`** 里，你可以直接看到按 **`game_id` 与不可逆哈希 `actor_id`（`uid_<16位十六进制>`）聚合的 7 日成本排行表**（`summarize_7d_cost_leaderboard`），哪个游戏或高频主体消耗最多一目了然，且全程不暴露明文邮箱。

---

## 7. 底层数据底座与自动化流水线（给技术同学的速查）

### 7.1 4 层 BigQuery 数仓与三环境隔离

所有数据统一托管在东京区 `asia-northeast1`：

- **4 层结构**：
  1. **Raw（仅 `prod`）**：`raw_game_ops`（内部日志/付费/工单）+ `raw_market`（Apple 日本 App Store Top 20，`$YYYYMMDD` 无 DML 幂等覆写，与内部数据物理分离）；
  2. **Staging & Snapshots**：1:1 清洗、统一转 JST（`*_at_jst`）、过滤测试号、动态汇率换算、`snap_users` / `snap_cs_tickets` SCD2 历史快照，外加 BQML 训练好的模型；
  3. **Intermediate（Ephemeral）**：`int_user_daily_summary` 预聚合防 Fan-out，不落物理表、零存储费；
  4. **Marts & Semantic Layer（`analytics_marts`）**：`dim_games`、`dim_fx_rates`、`fct_daily_kpi_summary`、`fct_game_events`（增量 3 日回看）、`fct_jp_appstore_daily_ranking`、`mart_ai_player_churn_context`、`mart_ml_*`、以及 8 个受控指标（`dau`、`paying_users`、`total_revenue_jpy`、`arppu_jpy`、`payer_conversion_rate`、`stage_fail_rate`、`high_risk_churn_players`、`avg_ltv_jpy`）。
- **`dev` / `ci` / `prod` 环境隔离**：
  - `dev`：`dev_<DBT_USER>_staging` / `dev_<DBT_USER>_analytics_marts`（5 GB 上限，开发者 ADC）；
  - `ci`：`ci_pr_<PR号>_staging` / `ci_pr_<PR号>_analytics_marts`（1 GB 上限，PR 关闭即删 + 每日清理超 72h 残留）；
  - `prod`：`staging` / `analytics_marts`（GitHub OIDC WIF 无密钥认证）。

### 7.2 自动化质量门禁：206 dbt + 637 pytest + 31 AI Eval

| 门禁类型 | 数量与覆盖范围 |
| :--- | :--- |
| **dbt 数据质量测试** | **206 条**（202 Generic 主键/非空/枚举/Contract/快照 + 4 Singular 自定义业务规则 SQL） |
| **离线 `pytest` 单体测试** | **637 条**（37 个测试文件，涵盖 Terraform IaC、OIDC RBAC、统一 UI 权限管理、双视图、反谄媚、BYOC/BQML、BYOK/SSRF、配额、MCP、App Store RSS 重试韧性、跨租户隔离等） |
| **黄金 AI Eval 评测集** | **31 条**（`--tier full` 31 / `--tier smoke` 15，横跨日/中/英 3 语，包含 2 条反谄媚红队用例 `react_orch_12` / `react_orch_13`；PR 自动跑离线 100% 门禁） |

### 7.3 独立只读 MCP Server（Claude Code / Cursor 也能直连）

[`mcp_server/`](../mcp_server/) 把所有只读查询工具和护栏抽离成标准 MCP 服务，暴露 **6 个只读工具**（`get_dbt_schema`、`get_semantic_metrics`、`execute_readonly_bigquery`、`search_internal_knowledge`、`get_jp_appstore_ranking`、`check_platform_health`）和 **3 个非敏感资源**（`liveops://tenant/config`、`liveops://semantic/metrics`、`liveops://dbt/schema`）。  
- 支持 `stdio`（参考 [`.mcp.json.example`](../.mcp.json.example)）与 `streamable-http`（Cloud Run 内网/OIDC IAM 鉴权）；
- 独立会话级 100 MB 预算 + 进程级每小时 2 GiB 总上限；
- 审计日志只输出到 `stderr` 且已脱敏，绝不污染 `stdout` JSON-RPC 通信。

### 7.4 6 条 GitHub Actions 自动化流水线

| 工作流文件 | 什么时候跑 | 干什么活 |
| :--- | :--- | :--- |
| `ci_lint_and_unit.yml` | PR / Push `main` / 手动 | `pre-commit` + 637 `pytest` + 31 条离线 AI Eval 门禁 + Terraform/TFLint/Checkov + Gitleaks + Docker 构建 |
| `eval_live_manual.yml` | 手动触发 | 真调在线 LLM 跑 `smoke`/`full` 回归评测并生成汇总报告 |
| `ci_dbt_slim.yml` | dbt/SQL/YAML/注册表变更 PR | 只构建变更下游（`state:modified+ --defer`）+ LLM 自动审查 SQL 治理规范 |
| `ci_dbt_cleanup.yml` | PR 关闭 & 每天 `03:00 JST` | 白名单安全删除 `ci_pr_*` 临时数据集及超 72h 残留 |
| `daily_liveops_report.yml` | 每天 `09:00 JST` / 手动 | 拉 App Store 榜 → `dbt run/test/snapshot` → 更新 `manifest.json` → 生成巡检日报 → 多渠道告警 → 自动提知识库 PR |
| `deploy_cloud_run.yml` | 手动触发 | 无密钥 OIDC 构建镜像 → 滚动更新 `liveops-mcp-server` 与 `liveops-agent-ui`（绝不开放 `allUsers`） |

---

## 8. 安全与隐私红线一览表

| 红线领域 | 具体机制（代码级强制） |
| :--- | :--- |
| **零硬编码敏感信息** | 严禁写入真实 GCP Project ID、API Key、密钥 JSON 或真实邮箱；`scripts/pre_review_check.py` 与 Gitleaks 每次提交自动扫描。 |
| **零 PII 出库与落盘** | `mart_ai_*` / `mart_ml_*` 只保留 `user_id`；认证主体只存不可逆哈希 `uid_<sha256[:16]>`；告警、附件、日志、MCP 审计全部经 `mask_pii_data()` 脱敏。 |
| **只读 SQL & 成本封顶** | AI 仅允许查 `analytics_marts`；禁止 `SELECT *`、`DROP/DELETE/UPDATE`、跨项目查询；单次提问累计上限 **100 MB**（剩不足 10 MB 拒绝）、最多 3 次 SQL、45 秒超时、80,000 输入 Token 软上限。 |
| **硬熔断防越狱** | 检测到危险 SQL 立即抛出 `SecurityViolationError` 终止循环，不喂回模型重试。 |
| **零公网裸奔 & 无密钥云端** | Cloud Run 严禁 `allUsers`；所有云端 CI/CD 与运行账号全部走最小权限 SA + GitHub OIDC WIF（零静态 JSON 密钥）。 |
| **反 SSRF 双重加固** | Webhook 告警通知（`notifier.py`）与自定义 OpenAI-Compatible LLM 端点（`_SafeLlmHttpTransport`）均强制 HTTPS、阻断私网/元数据 IP、禁 `3xx` 重定向。 |
| **租户与账号级 RBAC** | 默认 `STATIC_TENANT_ACCESS_MODE=admin_only`；非管理员无法访问内置静态游戏、他人 BYOC 游戏或历史无主租户；共享成员仅只读。 |

---

## 9. 快速上手与常见 FAQ

### 9.1 常用启动命令

```bash
# 1. 本地同步依赖（开发测试）
uv sync --frozen --all-groups

# 2. 运行前置检查（硬编码扫描 + Ruff + 637 pytest）
uv run python scripts/pre_review_check.py

# 3. 跑离线 AI Eval（无需 API Key，31/31 全绿）
GCP_PROJECT_ID="ci-dummy-project" uv run python evals/run_eval.py --mode offline --tier full --output-dir reports

# 4. 本地用 Docker Compose 启动网页 UI（http://localhost:8080）
cp .env.example .env
# 在 .env 中填入你的 <YOUR_GCP_PROJECT_ID> 与 <YOUR_GEMINI_API_KEY> 等
docker compose up agent-ui

# 5. 访问已部署在 Cloud Run 的生产 UI（IAM 安全代理隧道）
gcloud run services proxy liveops-agent-ui \
  --region=asia-northeast1 \
  --project="<YOUR_GCP_PROJECT_ID>" \
  --port=8080
```

> 完整的 Cloud Run 部署、OIDC 登录与环境变量防漂移操作见 [`docs/cloud_run_deployment.md`](cloud_run_deployment.md)。

### 9.2 常见 FAQ

**Q1：我用自己的 Google 账号登录后，为什么看不到内置的 `Chrono Quest` 和 `Aether Chronicle`？**  
A：这是**预期安全隔离行为**。平台默认开启 `STATIC_TENANT_ACCESS_MODE=admin_only`，只有 `ADMIN_EMAILS` 中的管理员能看到内置静态游戏。普通账号请点击页面上的 **`最初のゲームを接続`**，用弹窗自助接入自己的 BYOC 游戏或纯文档（KB-only）空间；若管理员希望全员只读查看内置游戏，可将环境变量改为 `all_readonly`。

**Q2：我只想要一个极简界面，怎么隐藏开发者调试区和 `運用・FinOps`？**  
A：确认环境变量 `APP_EDITION=auto`（OIDC 开启时普通用户默认就是极简版），或者直接设为 `APP_EDITION=user`。管理员在开发者版左侧边栏也可以随时打开 **`ユーザー版プレビュー`** 体验极简界面。

**Q3：接入 BYOC 后看板弹出黄色警告，说缺少 `mart_ml_*` 表怎么办？**  
A：说明你的项目开启了 `enable_bqml`（默认开），但还没跑过 BigQuery ML 训练。你可以三选一：① 不需要预测功能 → 在 BYOC 设置里关闭 `enable_bqml`（还能省扫描费）；② 接受训练费用 → 勾选确认后点一键后台训练（缺写权限时按提示补 `roles/bigquery.dataEditor`）；③ 纯只读合规 → 展开折叠区复制纯 SQL 去 BigQuery Console 手动跑。

**Q4：提问时提示“已达每日提问次数 / 平台预算上限”怎么办？**  
A：这是 `DAILY_USER_QUERY_LIMIT` 或 `DAILY_PLATFORM_LLM_BUDGET_USD` 保护熔断生效了。配额会在**次日自动重置**；如果当下急需分析，直接在会话里填入自己的临时 **BYOK API Key**（仅存浏览器内存，绝不落盘）就能继续使用。

**Q5：为什么我填写的自定义 LLM `base_url` 被拦截报错？**  
A：`_SafeLlmHttpTransport` 为了防 SSRF，只接受公网直连、无内嵌密码/参数/锚点且不返回 `3xx` 重定向的 `https://` 地址。请确认地址不是 `http://`、`localhost`、内网 IP 或会跳转的短链接。

**Q6：为什么我直接用浏览器打开 Cloud Run URL 会显示 `403 Forbidden`？**  
A：平台严禁对 `liveops-agent-ui` 开放 `allUsers` 公网裸奔。请先让管理员给你授予 `roles/run.invoker`，再用第 9.1 节的 `gcloud run services proxy` 命令建立加密隧道访问 `http://localhost:8080`（或由管理员按手册启用 IAP）。

**Q7：管理员后续执行 `terraform apply` 会不会把我在线上改好的配额环境变量覆盖掉？**  
A：V2 已在 Terraform 模块中同步声明了 `app_edition`、`daily_user_query_limit` 和 `daily_platform_llm_budget_usd` 三个变量。执行 `terraform plan/apply` 前，记得在本地 `terraform.tfvars`（或 `-var`）显式填入线上当前值（例如 `app_edition="auto"`、`daily_user_query_limit=30`、`daily_platform_llm_budget_usd=5.0`），就不会发生回退漂移。
