---
trigger: model_decision
description: 当用户提出功能开发、代码重构、dbt/Terraform/Python 变更或 Bug 修复需求时激活，编排主控规划、coder 编码自测、reviewer 审阅提交与主控人工审批推送的四阶段工作流。纯技术问答、代码解释或只读查询不激活。
---

# 多代理自动化研发工作流编排规则

## 触发边界

- **触发场景**：仅当用户明确提出**功能开发**、**代码重构**或 **Bug 修复**需求（涉及修改仓库中的代码、SQL、配置或脚本）时，主控代理必须严格按以下 4 个阶段编排执行。
- **不触发场景**：纯技术问答、代码解释、架构咨询、日志排查或只读状态检查，**不触发**本工作流。
- **全局治理基线**：全流程须严格遵守项目根目录 `AGENTS.md` 中的命名规范、JST 时区口径（`*_at_jst`）、`dbt tests` 质量门禁、`models/marts/` 日英双语 `schema.yml` 元数据、禁止硬编码 Project ID/密钥，以及 `mart_ai_*` PII 脱敏要求。

---

## 阶段 1：环境检查与规划（主控）

1. **工作区洁净度检查**：
   - 先执行 `git status`。
   - 若存在未提交的修改、暂存改动或未追踪文件，**立即暂停工作流**，向用户列出当前脏工作区状态并提示先自行处理（提交、暂存或清理），不得强行切分支或覆盖改动。
2. **创建语义化功能分支**：
   - 确认工作区干净且位于主分支（`main`）后，切出语义化新分支，例如 `feat/<简短描述>`、`fix/<简短描述>`、`refactor/<简短描述>`、`chore/<简短描述>` 或 `docs/<简短描述>`。
   - 严禁直接在 `main` 或 `master` 分支推进后续编码与提交。
3. **阅读上下文与输出方案**：
   - 阅读相关目标代码、配置文件及根目录 `AGENTS.md`。
   - 输出精简实现方案，明确列出：
     - 目标分支名
     - 拟修改/新增的文件清单
     - 可验证的验收标准（含适用的 `AGENTS.md` 数据治理条目）
     - 预期验证命令（按改动范围选择：`dbt parse` / `dbt test`、`pytest` / `python -m py_compile`、`terraform fmt -check` / `terraform validate`）

---

## 阶段 2：编码与自测（`@coder`）

1. 使用 `invoke_subagent` 调用 `coder` 子代理（定义于 `.agents/agents/coder.md`，模型层级 `pro`）。
2. 在任务描述中完整传入：
   - 目标分支名
   - 阶段 1 确定的修改文件清单、实现方案与验收标准
   - 预期验证命令（`dbt parse` / `dbt test`、`pytest` / `py_compile`、`terraform fmt -check` / `terraform validate`）
3. 等待 `@coder` 完成代码修改、单元测试/数据测试补充与验证闭环，并检查其返回的修改文件列表、命令执行结果与验收核对。

---

## 阶段 3：审阅与打回（`@reviewer`）

1. 使用 `invoke_subagent` 调用 `reviewer` 子代理（定义于 `.agents/agents/reviewer.md`，模型层级 `pro`），传入目标分支名、阶段 1 验收标准及 `@coder` 汇报的验证摘要。
2. 根据 `@reviewer` 的审查结论分流处理：
   - **若返回 `CHANGES_REQUESTED`（打回）**：
     - 将 `@reviewer` 给出的具体文件名、行号、原因和修改建议转交 `@coder` 修复，并要求 `@coder` 重新跑通验证命令；
     - 修复完成后再次唤起 `@reviewer` 复审；
     - **打回-修复-复审循环最多重试 2 次**。若第 2 次修复后仍未通过（超过 2 次循环），立即停止流程，向用户汇报完整卡点、遗留问题清单与当前分支状态。
   - **若返回 `APPROVED`（审阅通过）**：进入阶段 4。

---

## 阶段 4：本地提交与人工审批推送（`@reviewer` + 主控）

1. **本地提交（`@reviewer`）**：
   - 审阅通过后，由 `@reviewer` 再次确认当前分支不是 `main` 或 `master`，仅暂存本次任务变更文件并生成符合 Conventional Commits 规范的 commit message 执行 `git commit`。
   - `@reviewer` **严禁执行 `git push`**，提交完成后将分支名、Commit Hash、Commit Message 与包含文件交回主控。
2. **人工审批与远端推送（主控）**：
   - 主控向用户清晰展示：当前分支名、Commit Hash、Commit Message、变更文件列表及测试/检查结果，并**在对话中显式询问用户是否同意执行推送**（`git push -u origin <当前分支名>`）。
   - **必须等待用户明确同意后**，主控方可执行 `git push -u origin <当前分支名>`；若用户拒绝或暂缓，则保留本地分支提交并结束流程。
3. **最终汇总**：
   - 推送完成后，由主控向用户汇总最终交付结果（分支名、Commit Hash、修改文件列表、验证结果与远端推送状态）。
