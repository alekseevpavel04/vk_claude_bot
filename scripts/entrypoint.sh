#!/usr/bin/env bash
# Точка входа контейнера: поднимает локальный D-Bus и разблокированный
# gnome-keyring для хранения OAuth-токена Antigravity (`agy`), затем запускает бота.
#
# Кольцо ключей хранится в /home/bot/.local/share/keyrings (примонтировано на хосте
# вне workspace), поэтому авторизация переживает перезапуски и пересборки образа.
set -euo pipefail

BUS_SOCK="/tmp/bot-dbus.sock"
export DBUS_SESSION_BUS_ADDRESS="unix:path=${BUS_SOCK}"

mkdir -p "$HOME/.local/share/keyrings" "$HOME/.gemini/antigravity-cli" "$HOME/.claude"

if command -v dbus-daemon >/dev/null 2>&1; then
    rm -f "$BUS_SOCK"
    dbus-daemon --session --address="$DBUS_SESSION_BUS_ADDRESS" --fork --nopidfile
fi

if command -v gnome-keyring-daemon >/dev/null 2>&1; then
    # Пустой пароль на stdin создает или разблокирует дефолтный keyring без GUI.
    # Предупреждение про mlock при cap_drop: ALL безопасно и игнорируется.
    eval "$(printf '\n' | gnome-keyring-daemon --daemonize --unlock --components=secrets 2>/dev/null || true)"
fi

exec "$@"
