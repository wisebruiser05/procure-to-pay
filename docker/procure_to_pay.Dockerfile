# procure_to_pay.Dockerfile - the recipe for the Procure-to-Pay container image.
# Build and run it through docker-compose.yml:  docker compose up

FROM python:3.12-slim

# uv installs Python packages quickly. It is copied from its official image.
COPY --from=ghcr.io/astral-sh/uv:latest /uv /usr/local/bin/uv

WORKDIR /app
ENV PYTHONPATH=/app \
    PYTHONUNBUFFERED=1 \
    PROCURE_TO_PAY_EMBEDDING_CACHE_FOLDER=/opt/embedding-model

# 1. Install the libraries the system needs (listed in pyproject.toml under "procure_to_pay"), plus the
#    MCP server's and the test tools, so the whole test suite (including the MCP tests) runs in here.
#    This step is cached by Docker and only re-runs when pyproject.toml changes.
COPY pyproject.toml ./
RUN uv pip install --system --no-cache -r pyproject.toml --extra procure_to_pay --extra procure_to_pay_mcp --extra dev

# 2. Download the small text-embedding model once, at build time, so the system works offline.
RUN python -c "from fastembed import TextEmbedding; TextEmbedding('BAAI/bge-small-en-v1.5', cache_dir='/opt/embedding-model')"

# 3. Copy the application code and the company documents.
COPY alembic.ini ./
COPY procure_to_pay ./procure_to_pay
COPY procure_to_pay_mcp ./procure_to_pay_mcp
COPY data ./data
COPY tests ./tests

EXPOSE 8000
HEALTHCHECK --interval=10s --timeout=5s --start-period=30s --retries=5 \
    CMD python -c "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://localhost:8000/health').status == 200 else 1)"

CMD ["python", "-m", "procure_to_pay.startup"]
