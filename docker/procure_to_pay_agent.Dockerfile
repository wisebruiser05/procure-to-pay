# procure_to_pay_agent.Dockerfile - the recipe for the Procure-to-Pay agent container image.
# It holds only the agent and its page (http://localhost:8200). It reaches the company only through the
# MCP server, signs people in through the application, and uses free models: Groq's free plan for
# thinking, LM Studio for reading scans and photos.

FROM python:3.12-slim

COPY --from=ghcr.io/astral-sh/uv:latest /uv /usr/local/bin/uv

WORKDIR /app
ENV PYTHONPATH=/app \
    PYTHONUNBUFFERED=1

COPY pyproject.toml ./
RUN uv pip install --system --no-cache -r pyproject.toml --extra procure_to_pay_agent

COPY procure_to_pay_agent ./procure_to_pay_agent

# Runs as an ordinary user, not as root.
RUN useradd --create-home --uid 10001 agent
USER agent

EXPOSE 8200
HEALTHCHECK --interval=10s --timeout=5s --start-period=15s --retries=5 \
    CMD python -c "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://localhost:8200/health').status == 200 else 1)"

ENTRYPOINT ["python", "-m", "procure_to_pay_agent"]
