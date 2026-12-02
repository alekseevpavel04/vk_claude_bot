# Всё окружение бота живёт внутри образа: свой Node, свой Python, Claude Code и
# Antigravity CLI (`agy`). На VPS ничего не ставится, кроме самого Docker, поэтому
# соседние сервисы (в том числе VPN xray) бот не задевает.
FROM node:22-bookworm-slim

# Версия Claude Code CLI зафиксирована (совпадает с версией вшитой в claude-agent-sdk).
ARG CLAUDE_CODE_VERSION=2.1.294

# Системные пакеты:
# - python3, python3-venv, ca-certificates, git, curl — база и установка agy;
# - chromium и шрифты — «глаза» бота (bot/browser.py по CDP без Playwright);
# - poppler-utils — pdftoppm/pdfinfo для PDF;
# - dbus, gnome-keyring, libsecret-1-0 — хранилище OAuth-токена agy в headless Linux.
RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        python3 python3-venv ca-certificates git curl \
        chromium fonts-liberation fonts-dejavu-core fonts-noto-color-emoji \
        poppler-utils \
        dbus gnome-keyring libsecret-1-0 \
    && rm -rf /var/lib/apt/lists/* \
    && npm install -g "@anthropic-ai/claude-code@${CLAUDE_CODE_VERSION}" \
    && npm cache clean --force \
    && curl -fsSL https://antigravity.google/cli/install.sh | bash -s -- --dir /usr/local/bin \
    && rm -rf /root/.cache/antigravity

WORKDIR /app

COPY requirements.txt ./
RUN python3 -m venv /opt/venv \
    && /opt/venv/bin/pip install --no-cache-dir --upgrade pip \
    && /opt/venv/bin/pip install --no-cache-dir -r requirements.txt

ENV PATH="/opt/venv/bin:/usr/local/bin:${PATH}" \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    CHROMIUM_PATH=/usr/bin/chromium \
    AGY_CLI_DISABLE_AUTO_UPDATE=true

COPY bot ./bot
COPY scripts ./scripts

# Работаем не от root. uid фиксирован: deploy.sh отдаёт ему права на workspace
# и домашнюю папку на стороне хоста. Приводим переводы строк shell-скриптов к LF
# на случай сборки с Windows.
RUN useradd --create-home --uid 10001 bot \
    && mkdir -p /app/workspace /home/bot/.claude /home/bot/.gemini/antigravity-cli /home/bot/.local/share/keyrings \
    && sed -i 's/\r$//' /app/scripts/entrypoint.sh /app/scripts/agy_login.sh \
    && chmod +x /app/scripts/entrypoint.sh /app/scripts/agy_login.sh \
    && chown -R bot:bot /app /home/bot

USER bot

ENTRYPOINT ["/app/scripts/entrypoint.sh"]
CMD ["python", "-m", "bot.main"]
