# procure_to_pay_mcp.Dockerfile - the recipe for the Procure-to-Pay MCP server container image.
# It holds only the MCP server: no database access, no business rules and no key of its own. Every tool
# call goes to the Procure-to-Pay REST API with the caller's MCP key and the person it acts for (X-Acting-As).
#
#   HTTP (default):  docker compose up            -> http://localhost:8100/mcp
#   stdio:           docker run -i --rm --network procure-to-pay_default \
#                      -e PROCURE_TO_PAY_API_URL=http://procure-to-pay:8000 \
#                      -e PROCURE_TO_PAY_MCP_KEY -e PROCURE_TO_PAY_ACTING_AS=EMP-102 \
#                      procure-to-pay-mcp --stdio

FROM python:3.12-slim

COPY --from=ghcr.io/astral-sh/uv:latest /uv /usr/local/bin/uv

WORKDIR /app
ENV PYTHONPATH=/app \
    PYTHONUNBUFFERED=1

COPY pyproject.toml ./
RUN uv pip install --system --no-cache -r pyproject.toml --extra procure_to_pay_mcp

COPY procure_to_pay_mcp ./procure_to_pay_mcp

# Runs as an ordinary user, not as root.
RUN useradd --create-home --uid 10001 mcp
USER mcp

EXPOSE 8100
HEALTHCHECK --interval=10s --timeout=5s --start-period=10s --retries=5 \
    CMD python -c "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://localhost:8100/health').status == 200 else 1)"

ENTRYPOINT ["python", "-m", "procure_to_pay_mcp"]
