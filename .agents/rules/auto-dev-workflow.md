---
trigger: model_decision
description: 当用户提出功能开发、代码重构、dbt/Terraform/Python 变更或 Bug 修复需求时激活，编排主控规划、coder 编码自测、reviewer 审阅提交与主控推送的四阶段工作流。纯技术问答、代码解释或只读查询不激活。
---

# 多代理自动化研发工作流编排规则

## 1. 触发边界与轻重路径路由

> 全流程必须严格服从根目录 `AGENTS.md` 中的 **L0 不可变红线**与数据治理规则。

| 变更类型 | 适用路径 | 强制要求 |
| --- | --- | --- |
| 纯技术问答、代码解释、架构咨询、日志排查、只读检查 | **不触发本工作流** | 直接只读回答，不切分支、不改文件 |
| **纯文档/注释微调**（仅改动 `*.md`、`handover.md` 或纯文本注释，不涉及代码、SQL、YAML 配置或工作流逻辑） | **轻量路径** | 仍须在独立分支（`docs/*` / `chore/*`）修改并执行 `pre-commit` / 相关文档测试，可单轮核验后本地提交 |
| **代码/配置变更**（凡涉及 `dbt_project/models/`、`dbt_project/snapshots/`、`dbt_project/tests/`、`infra/terraform/`、`ai_demo/`、`scripts/`、`evals/`、`tests/`、`src/`、`.github/`、`games/*.yaml` 等） | **强制完整 4 阶段流** | 严禁跳过 `@coder` 自测、`scripts/pre_review_check.py` 前置门禁或 `@reviewer` 独立审阅 |

---

## 阶段 1：环境检查与规划（主控）

1. **工作区洁净度检查**：
   - 先执行 `git status`。
   - 若存在未提交的修改、暂存改动或未追踪文件，**立即暂停工作流**，向用户列出当前脏工作区状态并提示先自行处理（提交、暂存或清理），不得强行切分支或覆盖改动。
2. **创建语义化功能分支**：
   - 确认工作区干净且同步最新主分支（`main`）后，切出语义化新分支，例如 `feat/<简短描述>`、`fix/<简短描述>`、`refactor/<简短描述>`、`chore/<简短描述>` 或 `docs/<简短描述>`。
   - **L0 红线**：严禁直接在 `main` 或 `master` 分支推进后续编码、提交或推送。
3. **阅读上下文与输出方案**：
   - 阅读相关目标代码、配置文件及根目录 `AGENTS.md`。
   - 输出精简实现方案，明确列出：
     - 目标分支名与适用路径（轻量路径 / 完整 4 阶段流）
     - 拟修改/新增的文件清单
     - 可验证的验收标准（含适用的 `AGENTS.md` 数据治理条目）
     - 预期验证命令（必含 `uv run python scripts/pre_review_check.py`，并按改动范围补充 `dbt parse` / `dbt test`、`terraform fmt -check` / `terraform validate`、`pre-commit`）

---

## 阶段 2：编码与自测（`@coder`）

1. 使用 `invoke_subagent` 调用 `coder` 子代理（定义于 `.agents/agents/coder.md`，模型层级 `pro`）。
2. 在任务描述中完整传入目标分支名、修改文件清单、实现方案、验收标准及预期验证命令。
3. 等待 `@coder` 完成代码修改、测试补充、**运行前置门禁脚本 `uv run python scripts/pre_review_check.py`** 并返回符合证据先行契约的结构化汇报（`changed_files`、实际命令、原始 `exit_code`、测试计数、`unverified_items`）。

---

## 阶段 3：审阅与打回（`@reviewer`）

1. 使用 `invoke_subagent` 调用 `reviewer` 子代理（定义于 `.agents/agents/reviewer.md`，模型层级 `pro`），传入目标分支名、阶段 1 验收标准及 `@coder` 的原始命令输出摘要（`@reviewer` 将严格执行输入隔离与 Default-Reject 规则）。
2. 根据 `@reviewer` 的审查结论分流处理：
   - **若返回 `REJECT` / `CHANGES_REQUESTED`（打回）**：
     - 将 `@reviewer` 给出的具体文件名、行号、原因和修改建议转交 `@coder` 修复，并要求 `@coder` 重新跑通 `uv run python scripts/pre_review_check.py` 与全部验证命令；
     - 修复完成后再次唤起 `@reviewer` 复审；
     - **L0 熔断红线**：打回-修复-复审循环**最多重试 2 轮**。若第 2 次修复后仍未通过，立即停止流程，向用户汇报完整卡点、遗留问题清单与当前分支状态。
   - **若返回 `APPROVED`（审阅通过）**：进入阶段 4。

---

## 阶段 4：本地提交与远端推送（`@reviewer` + 主控）

1. **本地提交（`@reviewer`）**：
   - 审阅通过且确认 `scripts/pre_review_check.py` 的 `exit_code == 0` 后，由 `@reviewer` 再次确认当前分支不是 `main` 或 `master`，仅暂存本次任务变更文件并生成符合 Conventional Commits 规范的 commit message 执行 `git commit`。
   - `@reviewer` **严禁执行 `git push`**，提交完成后将分支名、Commit Hash、Commit Message 与包含文件交回主控。
2. **远端推送（主控）**：
   - 本仓库已授权主控在 `@reviewer` 返回 `APPROVED` 且完成本地提交后，直接对**功能分支**执行 `git push -u origin <当前分支名>`（若用户在本轮对话中显式要求“不要推送”或“仅本地提交”，则以用户当轮指令为准，保留本地提交并等待确认）。
   - **L0 红线**：任何情况下均严禁推送至 `main` 或 `master`。
3. **最终汇总**：
   - 推送（或本地提交）完成后，由主控向用户汇总最终交付结果（分支名、Commit Hash、修改文件列表、验证结果与远端推送状态）。
