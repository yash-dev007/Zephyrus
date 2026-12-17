FROM python:3.14-slim@sha256:f57c4c23b985d95deea5bc5249e2f9c8a512b4cc9d5d3fd31900cbd2f5f0a604
RUN --mount=type=cache,target=/var/cache/apt,sharing=locked \
    --mount=type=cache,target=/var/lib/apt,sharing=locked \
    apt-get update && apt-get install -y --no-install-recommends chromium fonts-liberation nodejs npm
WORKDIR /opt/browser
COPY package*.json ./
RUN npm ci --omit=dev --ignore-scripts --no-audit --no-fund \
    && node_modules/.bin/playwright-mcp --version && chromium --version
ENV HOME=/tmp
USER 1000:1000
WORKDIR /tmp
ENTRYPOINT ["/opt/browser/node_modules/.bin/playwright-mcp", "--headless", "--isolated", "--sandbox", "--caps", "vision", "--executable-path", "/usr/bin/chromium", "--host", "0.0.0.0", "--allowed-hosts", "browser:8931", "--port", "8931"]
