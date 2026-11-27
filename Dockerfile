# Mail-Entwurfs-Agent. Lokal bauen (linux/amd64), per docker save auf den VPS, nie auf dem Server bauen.
FROM python:3.12-slim

ARG CLAUDE_CODE_VERSION=2.1.296

RUN apt-get update \
 && apt-get install -y --no-install-recommends ca-certificates curl tini \
 && rm -rf /var/lib/apt/lists/* \
 && useradd --create-home --uid 10001 agent \
 && mkdir -p /data /secrets /app \
 && chown agent:agent /data /secrets

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# Claude Code CLI: feste Version direkt laden und gegen die Pruefsumme aus dem Manifest pruefen.
# Nur fuer `claude -p` mit Abo-Token (CLAUDE_CODE_OAUTH_TOKEN).
ARG TARGETARCH
RUN set -eu; \
    case "${TARGETARCH:-amd64}" in amd64) plat=linux-x64 ;; arm64) plat=linux-arm64 ;; *) exit 1 ;; esac; \
    base="https://downloads.claude.ai/claude-code-releases/${CLAUDE_CODE_VERSION}"; \
    curl -fsSL "$base/manifest.json" -o /tmp/manifest.json; \
    sum=$(python -c "import json,sys; print(json.load(open('/tmp/manifest.json'))['platforms'][sys.argv[1]]['checksum'])" "$plat"); \
    curl -fsSL "$base/$plat/claude" -o /usr/local/bin/claude; \
    echo "$sum  /usr/local/bin/claude" | sha256sum -c -; \
    chmod 755 /usr/local/bin/claude; rm -f /tmp/manifest.json; \
    /usr/local/bin/claude --version

USER agent
ENV PYTHONUNBUFFERED=1 \
    MA_DATA_DIR=/data \
    MA_ACCOUNTS_FILE=/secrets/accounts.json \
    MA_PORT=8080 \
    CLAUDE_CONFIG_DIR=/data/claude-config \
    DISABLE_AUTOUPDATER=1 \
    CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC=1 \
    TZ=Europe/Berlin

COPY --chown=agent:agent mail_agent ./mail_agent

EXPOSE 8080
HEALTHCHECK --interval=60s --timeout=5s --start-period=20s --retries=3 \
  CMD python -c "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8080/health', timeout=4).status == 200 else 1)"

ENTRYPOINT ["/usr/bin/tini", "--"]
CMD ["python", "-m", "mail_agent.app", "serve"]
