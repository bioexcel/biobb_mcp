# BioBB MCP server (Streamable HTTP). Build from the repository root:
#   docker build -f deploy/Dockerfile -t ghcr.io/bioexcel/biobb_mcp:dev .
FROM python:3.12-slim

LABEL org.opencontainers.image.source="https://github.com/bioexcel/biobb_mcp" \
      org.opencontainers.image.description="MCP server that turns plain-language requests into runnable BioBB workflows" \
      org.opencontainers.image.licenses="Apache-2.0"

RUN useradd --create-home --uid 10001 biobb && mkdir -p /data/bundles && chown biobb /data/bundles
WORKDIR /app
COPY pyproject.toml README.md LICENSE ./
COPY biobb_mcp ./biobb_mcp
RUN pip install --no-cache-dir . && rm -rf /root/.cache

USER biobb
ENV BIOBB_MCP_BUNDLES_DIR=/data/bundles \
    BIOBB_MCP_BUNDLE_TTL_DAYS=30 \
    PYTHONUNBUFFERED=1
VOLUME ["/data/bundles"]
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s --retries=3 \
  CMD python -c "import sys, urllib.request; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8000/health', timeout=4).status == 200 else 1)"

# Deployment: deploy/README.md. The public URLs come from the environment and the arguments (deploy/compose.yml):
#   BIOBB_MCP_PUBLIC_URL                         e.g. https://mmb.irbbarcelona.org/biobb-mcp
#   --serve-downloads --download-url <url>       e.g. https://mmb.irbbarcelona.org/biobb-mcp/downloads
ENTRYPOINT ["biobb-mcp", "--transport", "streamable-http", "--host", "0.0.0.0", "--port", "8000"]
