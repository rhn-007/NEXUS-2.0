"""Real health checks against the local Ollama server (no Qt).

Every result comes from Ollama's own HTTP API:

    GET  /api/version   server reachable, and its version
    GET  /api/tags      models that are installed
    GET  /api/ps        models that are loaded right now, and where they run
    POST /api/chat      a one-token request, to prove the model really answers

Nothing here guesses. If Ollama cannot be reached the server is OFFLINE; a
model is only LOADED when /api/ps lists it; compute placement is only reported
when /api/ps gives sizes for the loaded model.
"""

import time
from dataclasses import dataclass, field

import requests

from ai.ollama import DEFAULT_MODEL, get_keep_alive, model_options, placement_text

# Mirrors the address OllamaClient uses (ai/ollama.py). The assistant's real
# address is compared with this once it exists; see base_url_of().
DEFAULT_BASE_URL = "http://localhost:11434"

QUICK_TIMEOUT = 3.0
WARM_UP_TIMEOUT = 180.0

ONLINE = "ONLINE"
OFFLINE = "OFFLINE"
WARNING = "WARNING"


def base_url_of(chat_url):
    """'http://host:11434/api/chat' -> 'http://host:11434'."""

    text = str(chat_url or DEFAULT_BASE_URL).strip().rstrip("/")

    for suffix in ("/api/chat", "/api/generate", "/api"):
        if text.endswith(suffix):
            return text[:-len(suffix)]

    return text


def normalise_name(name):
    """Ollama lists 'llama3' as 'llama3:latest'; compare on that basis."""

    name = str(name or "").strip().lower()

    if name and ":" not in name:
        name += ":latest"

    return name


def same_model(a, b):
    return bool(a) and normalise_name(a) == normalise_name(b)


@dataclass
class OllamaReport:
    base_url: str = DEFAULT_BASE_URL
    model: str = DEFAULT_MODEL
    server: str = OFFLINE                 # ONLINE / OFFLINE
    server_detail: str = ""               # version, or why it is offline
    installed: list = field(default_factory=list)
    model_installed: bool = False
    loaded: bool = False
    placement: str = ""                   # e.g. "100% CPU"; "" when unknown
    loaded_detail: str = ""
    error: str = ""

    @property
    def server_online(self):
        return self.server == ONLINE


def configured_target():
    """
    The URL and model NEXUS is configured to use, read from the real client
    class (a cheap object: it opens no connection). Falls back to the module
    defaults only if the client cannot be created.
    """

    try:
        from ai.ollama import OllamaClient
        client = OllamaClient()
        return base_url_of(client.url), str(client.model)
    except Exception:
        return DEFAULT_BASE_URL, DEFAULT_MODEL


def _get_json(base_url, path, timeout):
    reply = requests.get(base_url + path, timeout=timeout)
    reply.raise_for_status()
    return reply.json()


def describe_error(error):
    """A short, readable reason for a failed request."""

    if isinstance(error, requests.exceptions.ConnectionError):
        return "connection refused (Ollama is not running)"

    if isinstance(error, requests.exceptions.Timeout):
        return "no answer (timed out)"

    return str(error) or error.__class__.__name__


def probe(base_url=DEFAULT_BASE_URL, model=DEFAULT_MODEL, timeout=QUICK_TIMEOUT):
    """
    Ask Ollama what is true right now. Never raises; the report says what
    could and could not be established.
    """

    report = OllamaReport(base_url=base_url, model=model)

    try:
        version = _get_json(base_url, "/api/version", timeout)
        report.server = ONLINE
        report.server_detail = f"version {version.get('version', '?')}"
    except (requests.RequestException, ValueError) as error:
        report.server = OFFLINE
        report.server_detail = describe_error(error)
        report.error = report.server_detail
        return report

    try:
        tags = _get_json(base_url, "/api/tags", timeout)
        report.installed = [
            str(item.get("name") or item.get("model") or "")
            for item in tags.get("models") or []
        ]
        report.model_installed = any(same_model(model, n) for n in report.installed)
    except (requests.RequestException, ValueError) as error:
        report.error = f"could not list installed models: {describe_error(error)}"
        return report

    try:
        running = _get_json(base_url, "/api/ps", timeout).get("models") or []
    except (requests.RequestException, ValueError) as error:
        report.error = f"could not read running models: {describe_error(error)}"
        return report

    for item in running:
        if same_model(model, item.get("name") or item.get("model")):
            report.loaded = True
            report.placement = placement_text([item], item.get("name") or item.get("model")) or ""
            size = item.get("size") or 0
            report.loaded_detail = (
                f"{size / 1e9:.1f} GB in memory" if size else "loaded"
            )
            break

    return report


def warm_up(base_url=DEFAULT_BASE_URL, model=DEFAULT_MODEL, timeout=WARM_UP_TIMEOUT):
    """
    Load the model and make it produce one token, using the same keep-alive
    and options as real requests so Ollama does not reload it afterwards.

    Returns (ok, seconds, error_text).
    """

    options = dict(model_options())
    options["num_predict"] = 1

    payload = {
        "model": model,
        "messages": [{"role": "user", "content": "ok"}],
        "stream": False,
        "keep_alive": get_keep_alive(),
        "options": options,
    }

    started = time.monotonic()

    try:
        reply = requests.post(base_url + "/api/chat", json=payload, timeout=timeout)
    except requests.RequestException as error:
        return False, time.monotonic() - started, describe_error(error)

    elapsed = time.monotonic() - started

    if not reply.ok:
        text = ""
        try:
            text = reply.json().get("error", "")
        except ValueError:
            text = reply.text[:200]
        return False, elapsed, f"HTTP {reply.status_code}: {text}".strip()

    try:
        data = reply.json()
    except ValueError:
        return False, elapsed, "Ollama sent an unreadable reply"

    if "message" not in data:
        return False, elapsed, data.get("error") or "the reply had no message"

    return True, elapsed, ""
