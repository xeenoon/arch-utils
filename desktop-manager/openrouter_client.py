#!/usr/bin/env python3
import json
import os
import shlex
import urllib.error
import urllib.request


APP_DIR = os.path.dirname(os.path.abspath(__file__))
DOTENV_PATH = os.path.join(APP_DIR, ".env")
API_URL = "https://openrouter.ai/api/v1/chat/completions"
MODEL = "qwen/qwen3-32b:nitro"
SYSTEM_PROMPT = "Answer succinctly."
DEFAULT_TIMEOUT = 90
KEY_NAMES = (
    "OPENROUTER_API_KEY",
    "OPENROUTER_KEY",
    "OR_API_KEY",
    "key",
    "KEY",
)


def _parse_dotenv_line(line: str) -> tuple[str, str] | None:
    line = line.strip()
    if not line or line.startswith("#"):
        return None
    if line.startswith("export "):
        line = line[len("export "):].lstrip()
    if "=" not in line:
        return None
    name, value = line.split("=", 1)
    name = name.strip()
    if not name:
        return None
    value = value.strip()
    if value:
        try:
            parts = shlex.split(value, comments=False, posix=True)
            value = parts[0] if parts else ""
        except ValueError:
            value = value.strip("'\"")
    return name, value


def _load_dotenv() -> dict[str, str]:
    values = {}
    try:
        with open(DOTENV_PATH, encoding="utf-8") as handle:
            for line in handle:
                parsed = _parse_dotenv_line(line)
                if parsed is not None:
                    name, value = parsed
                    values[name] = value
    except OSError:
        pass
    return values


def api_key() -> str:
    dotenv = None
    for name in KEY_NAMES:
        value = os.environ.get(name)
        if value:
            return value
        if dotenv is None:
            dotenv = _load_dotenv()
        value = dotenv.get(name)
        if value:
            return value
    raise RuntimeError(
        "OpenRouter key not found in environment or .env "
        f"({', '.join(KEY_NAMES)})"
    )


def _headers() -> dict[str, str]:
    return {
        "Authorization": f"Bearer {api_key()}",
        "Content-Type": "application/json",
        "HTTP-Referer": "https://github.com/ccw100/wifi-popup",
        "X-OpenRouter-Title": "wifi-popup search",
    }


def _request_body(text: str) -> bytes:
    return json.dumps({
        "model": MODEL,
        "stream": True,
        "temperature": 0.35,
        "max_tokens": 900,
        "reasoning": {"effort": "none", "exclude": True},
        "messages": [
            {"role": "system", "content": SYSTEM_PROMPT},
            # Qwen3's model-native switch is honored even when a routed
            # provider ignores OpenRouter's generic reasoning effort setting.
            {"role": "user", "content": f"{text}\n/no_think"},
        ],
    }).encode("utf-8")


def _read_error(exc: urllib.error.HTTPError) -> str:
    try:
        payload = exc.read().decode("utf-8", errors="replace")
    except OSError:
        payload = ""
    try:
        message = (json.loads(payload).get("error") or {}).get("message")
    except ValueError:
        message = ""
    return message or payload.strip() or f"HTTP {exc.code}"


def _iter_sse_lines(response):
    buffer = b""
    while True:
        chunk = response.read(4096)
        if not chunk:
            break
        buffer += chunk
        while b"\n" in buffer:
            line, buffer = buffer.split(b"\n", 1)
            yield line.decode("utf-8", errors="replace").strip()
    if buffer.strip():
        yield buffer.decode("utf-8", errors="replace").strip()


def query(text: str, on_delta=None, timeout: int = DEFAULT_TIMEOUT) -> str:
    request = urllib.request.Request(
        API_URL,
        data=_request_body(text),
        headers=_headers(),
        method="POST",
    )
    parts = []
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            for line in _iter_sse_lines(response):
                if not line or line.startswith(":"):
                    continue
                if not line.startswith("data:"):
                    continue
                data = line.removeprefix("data:").strip()
                if data == "[DONE]":
                    break
                try:
                    payload = json.loads(data)
                except ValueError:
                    continue
                error = payload.get("error")
                if error:
                    raise RuntimeError(error.get("message", "OpenRouter stream error"))
                for choice in payload.get("choices") or []:
                    delta = (choice.get("delta") or {}).get("content") or ""
                    if not delta:
                        continue
                    parts.append(delta)
                    if on_delta is not None:
                        on_delta(delta)
    except urllib.error.HTTPError as exc:
        raise RuntimeError(_read_error(exc)) from exc
    except urllib.error.URLError as exc:
        raise RuntimeError(str(exc.reason)) from exc

    answer = "".join(parts).strip()
    if not answer:
        raise RuntimeError("OpenRouter returned no answer")
    return answer
