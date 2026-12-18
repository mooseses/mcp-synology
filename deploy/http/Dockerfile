# mcp-synology over streamable HTTP, behind its own Tailscale Funnel node.
# Built by docker-compose.yml in this folder, with the repository root as the build context.

FROM python:3.12-slim AS build
ENV PIP_NO_CACHE_DIR=1 PIP_DISABLE_PIP_VERSION_CHECK=1
WORKDIR /src
RUN pip install "uv>=0.5,<1"
COPY pyproject.toml uv.lock README.md LICENSE ./
COPY src ./src
# The versions uv.lock pins, then the project itself without resolving again.
RUN uv export --frozen --no-dev --no-emit-project --no-hashes -o /tmp/requirements.txt \
 && pip install --prefix=/install -r /tmp/requirements.txt \
 && pip install --prefix=/install --no-deps .

FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    HOME=/tmp \
    DATA_DIR=/app/data \
    LISTEN_HOST=0.0.0.0 \
    LISTEN_PORT=8767 \
    SYNOLOGY_UPDATE_NOTICES=false
COPY --from=build /install /usr/local
RUN useradd --system --uid 10001 --no-create-home --shell /usr/sbin/nologin mcp \
 && mkdir -p /app/data /app/config && chown 10001:10001 /app/data
WORKDIR /app
USER 10001:10001
EXPOSE 8767
CMD ["mcp-synology", "serve", "--transport", "http", "--config", "/app/config/config.yaml"]
