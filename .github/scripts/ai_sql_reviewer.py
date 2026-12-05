"""Automated DeepSeek AI SQL governance reviewer for GitHub Actions PRs."""

import os
import sys
from pathlib import Path

from openai import OpenAI


def build_review_prompt(agents_md: str, diff_content: str) -> str:
    """Build the governance review prompt from AGENTS.md and the PR SQL/YAML diff."""
    return f"""
你是一位资深 Google Cloud 数据架构师。请严格对照以下项目治理规范（AGENTS.md），
审查本次 Pull Request 中的 dbt SQL/YAML 变更。

### 项目治理规范 (AGENTS.md)
{agents_md}

### 本次 PR 代码变更 (Git Diff)
```diff
{diff_content[:25000]}
```

请按以下结构输出简洁、可执行的中文审查意见（Markdown 格式）：
1. **总体结论**：`PASS` / `WARNING` / `BLOCK`
2. **合规性检查**：
   - 命名规范（`snake_case`、`*_at_jst`、禁止 `SELECT *`）
   - 数据质量门禁（主键 `unique`/`not_null`、枚举 `accepted_values`）
   - Mart 层日英双语 `description`（面向 AI/Text-to-SQL）
   - 安全与隐私合规（无硬编码 Project ID / 密钥、`mart_ai_*` 无 PII 暴露）
3. **具体修改建议**：如有问题请给出具体文件路径与修改建议；若仅包含注释或完全合规，请简明说明原因。
""".strip()


def main() -> None:
    """Read PR SQL/YAML diff, invoke DeepSeek API review, and write review_comment.md."""
    diff_path = Path("pr_diff.txt")
    if not diff_path.exists() or not diff_path.read_text(encoding="utf-8").strip():
        print("No SQL or YAML changes detected. Skipping AI review.")
        return

    api_key = os.environ.get("DEEPSEEK_API_KEY", "").strip()
    if not api_key:
        print("Error: DEEPSEEK_API_KEY environment variable is not set.", file=sys.stderr)
        sys.exit(1)

    diff_content = diff_path.read_text(encoding="utf-8")
    agents_path = Path("AGENTS.md")
    agents_md = agents_path.read_text(encoding="utf-8") if agents_path.exists() else ""

    prompt = build_review_prompt(agents_md, diff_content)
    base_url = os.environ.get("DEEPSEEK_BASE_URL", "https://api.deepseek.com").strip()
    model_name = os.environ.get("DEEPSEEK_MODEL", "deepseek-chat").strip()

    client = OpenAI(base_url=base_url, api_key=api_key)
    response = client.chat.completions.create(
        model=model_name,
        messages=[{"role": "user", "content": prompt}],
    )

    if isinstance(response, str) or not getattr(response, "choices", None):
        print(
            f"Error: Unexpected response from DeepSeek API: {response!r}",
            file=sys.stderr,
        )
        sys.exit(1)

    review_text = (response.choices[0].message.content or "").strip()
    if not review_text:
        print("Error: DeepSeek API returned an empty review response.", file=sys.stderr)
        sys.exit(1)

    comment_body = f"## 🤖 AI SQL Governance Review (DeepSeek)\n\n{review_text}\n"
    Path("review_comment.md").write_text(comment_body, encoding="utf-8")
    print(f"Generated review_comment.md using model '{model_name}'.")


if __name__ == "__main__":
    main()
