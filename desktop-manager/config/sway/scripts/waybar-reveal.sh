#!/usr/bin/env bash
set -euo pipefail

BAR_ID="${BAR_ID:-mainbar}"
REVEAL_MS="${REVEAL_MS:-2200}"
STATE_DIR="${XDG_RUNTIME_DIR:-/tmp}/waybar-reveal"
LOCK_FILE="$STATE_DIR/active.pid"
DEADLINE_FILE="$STATE_DIR/deadline_ms"
LISTENER_FILE="$STATE_DIR/listener.pid"
ACTIVE_POPUP_FILE="${XDG_RUNTIME_DIR:-/tmp}/waybar-popup-active"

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

set_sandbox_bars() {
    local state="$1" sock
    sock="$(detect_swaysock)" || return 0
    swaymsg -s "$sock" "bar mainbar hidden_state $state" >/dev/null || true
    swaymsg -s "$sock" "bar bottombar hidden_state $state" >/dev/null || true
}

hold() {
    set_sandbox_bars show
}

release_hold() {
    # Let a click dispatched during the chord publish its popup state first.
    sleep 0.05
    if [[ -s "$ACTIVE_POPUP_FILE" ]]; then
        return 0
    fi
    set_sandbox_bars hide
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

    # -r keeps the event compact. Without it swaymsg pretty-prints, emitting
    # `"change": "focus"` with a space, which the pattern below silently fails
    # to match -- the listener stays up and reveals nothing. The match strips
    # whitespace anyway so neither format can break it again.
    swaymsg -r -s "$sock" -t subscribe '["workspace"]' |
    while IFS= read -r line; do
        if [[ "${line//[[:space:]]/}" == *'"change":"focus"'* ]]; then
            "$0" ping
        fi
    done
}

case "${1:-}" in
    ping)
        # Sandbox bars use Sway's native Control+Mod1 hold state. A deadline
        # worker would leave them visible after the modifiers are released.
        [[ "$(id -un)" == "sandbox" ]] && exit 0
        ping
        ;;
    worker)
        [[ "$(id -un)" == "sandbox" ]] && exit 0
        worker
        ;;
    listen)
        # Workspace-focus timers are useful on the host, but violate the
        # sandbox's strict press-and-hold reveal behavior.
        [[ "$(id -un)" == "sandbox" ]] && exit 0
        listen
        ;;
    hold)
        hold
        ;;
    release)
        release_hold
        ;;
    *)
        echo "usage: $0 {ping|worker|listen|hold|release}" >&2
        exit 1
        ;;
esac
