# Claude Code (unmodified, from Anthropic) plus the Playwright browser.
FROM mcr.microsoft.com/playwright/mcp:latest
USER root
RUN apt-get update && apt-get install -y --no-install-recommends python3 && rm -rf /var/lib/apt/lists/* \
    && npm install -g @anthropic-ai/claude-code \
    && mkdir -p /home/node/.claude && chown -R node:node /home/node/.claude
COPY deployz/runner.py /opt/runner.py
USER node
ENV CLAUDE_CONFIG_DIR=/home/node/.claude DISABLE_AUTOUPDATER=1 CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC=1
ENTRYPOINT ["/usr/bin/tini", "-s", "--"]
CMD ["python3", "/opt/runner.py"]
