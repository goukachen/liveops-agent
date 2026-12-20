FROM python:3.11-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /app

COPY --from=ghcr.io/astral-sh/uv:0.6.14 /uv /uvx /usr/local/bin/

COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --only-group agent --no-install-project --no-dev

ENV PATH="/app/.venv/bin:$PATH"

COPY games/ ./games/
COPY .streamlit/ ./.streamlit/
COPY ai_demo/ ./ai_demo/
COPY mcp_server/ ./mcp_server/
COPY scripts/train_and_score_bqml.py ./scripts/train_and_score_bqml.py
COPY dbt_project/models/marts/*.yml ./dbt_project/models/marts/

EXPOSE 8080

CMD ["streamlit", "run", "ai_demo/app.py", "--server.port=8080", "--server.address=0.0.0.0", "--server.headless=true"]
