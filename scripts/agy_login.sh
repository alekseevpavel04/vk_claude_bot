#!/usr/bin/env bash
# Одноразовый OAuth-вход Antigravity (`agy`) внутри контейнера.
# Вызывается через: ./deploy/deploy.sh agy-login
set -euo pipefail

BUS_SOCK="/tmp/bot-dbus.sock"
export DBUS_SESSION_BUS_ADDRESS="unix:path=${BUS_SOCK}"
export AGY_CLI_DISABLE_AUTO_UPDATE=true

# Заставляем agy использовать SSH OAuth-поток (печать ссылки и ввод кода в терминале),
# потому что внутри контейнера нет графического браузера.
export SSH_CONNECTION="${SSH_CONNECTION:-docker 1 docker 22}"

if [[ ! -S "$BUS_SOCK" ]] && command -v dbus-daemon >/dev/null 2>&1; then
    dbus-daemon --session --address="$DBUS_SESSION_BUS_ADDRESS" --fork --nopidfile
    if command -v gnome-keyring-daemon >/dev/null 2>&1; then
        eval "$(printf '\n' | gnome-keyring-daemon --daemonize --unlock --components=secrets 2>/dev/null || true)"
    fi
fi

echo "=== Вход в Antigravity внутри контейнера ==="
echo "1. Если agy попросит выбрать вход — выбери Google OAuth."
echo "2. Открой показанную ссылку в браузере на компьютере, войди в аккаунт и вставь код сюда."
echo "3. После входа выйди из TUI командой /exit (или Ctrl+D дважды)."
echo

cd /app/workspace
agy
echo
echo "=== Проверяю квоты ==="
agy usage --json | head -c 400
echo
