#!/usr/bin/env bash
set -euo pipefail

BAR_ID="${BAR_ID:-mainbar}"
REVEAL_MS="${REVEAL_MS:-2200}"
STATE_DIR="${XDG_RUNTIME_DIR:-/tmp}/waybar-reveal"
LOCK_FILE="$STATE_DIR/active.pid"
DEADLINE_FILE="$STATE_DIR/deadline_ms"
LISTENER_FILE="$STATE_DIR/listener.pid"

detect_swaysock() {
    if [[ -n "${SWAYSOCK:-}" && -S "${SWAYSOCK:-}" ]]; then
        printf '%s\n' "$SWAYSOCK"
        return 0
    fi

    local candidate
    candidate="$(find "${XDG_RUNTIME_DIR:-/run/user/$(id -u)}" -maxdepth 1 -type s -name 'sway-ipc.*.sock' 2>/dev/null | head -n 1 || true)"
    [[ -n "$candidate" ]] || return 1
    printf '%s\n' "$candidate"
}

now_ms() {
    # bash builtin (no date fork): EPOCHREALTIME is "sec.usec"
    local t="$EPOCHREALTIME"
    local sec="${t%.*}" usec="${t#*.}"
    printf '%s\n' "$(( sec * 1000 + 10#${usec:0:3} ))"
}

read_deadline() {
    local value=""
    read -r value < "$DEADLINE_FILE" 2>/dev/null || true
    printf '%s\n' "${value:-0}"
}

write_deadline() {
    local deadline="$1"
    mkdir -p "$STATE_DIR"
    printf '%s\n' "$deadline" > "${DEADLINE_FILE}.tmp"
    mv "${DEADLINE_FILE}.tmp" "$DEADLINE_FILE"
}

show_bar() {
    local sock
    sock="$(detect_swaysock)" || return 0
    swaymsg -s "$sock" "bar $BAR_ID hidden_state show" >/dev/null || true
}

hide_bar() {
    local sock
    sock="$(detect_swaysock)" || return 0
    swaymsg -s "$sock" "bar $BAR_ID hidden_state hide" >/dev/null || true
}

lock_is_live() {
    [[ -f "$LOCK_FILE" ]] || return 1
    local pid
    pid="$(cat "$LOCK_FILE" 2>/dev/null || true)"
    [[ -n "$pid" ]] || return 1
    kill -0 "$pid" 2>/dev/null
}

listener_is_live() {
    [[ -f "$LISTENER_FILE" ]] || return 1
    local pid
    pid="$(cat "$LISTENER_FILE" 2>/dev/null || true)"
    [[ -n "$pid" ]] || return 1
    kill -0 "$pid" 2>/dev/null
}

start_worker_if_needed() {
    mkdir -p "$STATE_DIR"

    if lock_is_live; then
        return 0
    fi

    rm -f "$LOCK_FILE"
    nohup "$0" worker >/dev/null 2>&1 &
}

worker() {
    mkdir -p "$STATE_DIR"
    echo "$BASHPID" > "$LOCK_FILE"
    trap 'rm -f "$LOCK_FILE"' EXIT

    show_bar

    while true; do
        local now deadline
        now="$(now_ms)"
        deadline="$(read_deadline)"

        if (( now < deadline )); then
            sleep 0.10
            continue
        fi

        sleep 0.10
        now="$(now_ms)"
        deadline="$(read_deadline)"
        if (( now >= deadline )); then
            break
        fi
    done

    hide_bar
}

ping() {
    write_deadline "$(( $(now_ms) + REVEAL_MS ))"
    start_worker_if_needed
}

listen() {
    mkdir -p "$STATE_DIR"
    local sock
    sock="$(detect_swaysock)" || exit 1

    if listener_is_live; then
        local pid
        pid="$(cat "$LISTENER_FILE" 2>/dev/null || true)"
        if [[ -n "$pid" && "$pid" != "$BASHPID" ]]; then
            kill "$pid" 2>/dev/null || true
            for _ in {1..40}; do
                kill -0 "$pid" 2>/dev/null || break
                sleep 0.05
            done
        fi
    fi

    rm -f "$LISTENER_FILE"
    echo "$BASHPID" > "$LISTENER_FILE"
    trap 'rm -f "$LISTENER_FILE"' EXIT

    swaymsg -s "$sock" -t subscribe '["workspace"]' |
    while IFS= read -r line; do
        if [[ "$line" == *'"change":"focus"'* ]]; then
            "$0" ping
        fi
    done
}

case "${1:-}" in
    ping)
        ping
        ;;
    worker)
        worker
        ;;
    listen)
        listen
        ;;
    *)
        echo "usage: $0 {ping|worker|listen}" >&2
        exit 1
        ;;
esac
