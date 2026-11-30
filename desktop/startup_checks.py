"""Start-up checks that run after the assistant is built (no Qt).

Each returns (status, detail) using the start-up model's status names. They
take their inputs as arguments so they can be tested without hardware.
"""

from pathlib import Path

from desktop.ollama_health import same_model
from desktop.startup_model import FAILED, OK, WARNING


def check_speech_files(speaker):
    """Piper's program and the chosen voice file must really exist."""

    piper = Path(str(getattr(speaker, "piper", "")))
    voice = Path(str(getattr(speaker, "model", "")))

    missing = []
    if not piper.is_file():
        missing.append(f"Piper program not found: {piper}")
    if not voice.is_file():
        missing.append(f"voice model not found: {voice}")

    if missing:
        return FAILED, "; ".join(missing)

    return OK, voice.name


def check_microphone(query_devices):
    """
    `query_devices(kind="input")` is sounddevice's own call. A machine with no
    input device raises or returns nothing; that is reported, not guessed.
    """

    try:
        device = query_devices(kind="input")
    except Exception as error:
        return WARNING, f"no usable microphone ({error})"

    if not device:
        return WARNING, "no input device"

    name = device.get("name") if isinstance(device, dict) else str(device)
    return OK, str(name or "default input device")


def check_target(assistant, checked_url, checked_model):
    """
    The health checks used a URL and model read from OllamaClient. If the live
    assistant uses another one, say so, so the checks can be repeated for it.
    Returns (url, model, changed).
    """

    llm = getattr(assistant, "llm", None)
    url = str(getattr(llm, "url", "") or checked_url)
    model = str(getattr(llm, "model", "") or checked_model)

    from desktop.ollama_health import base_url_of

    changed = (
        base_url_of(url) != base_url_of(checked_url)
        or not same_model(model, checked_model)
    )

    return url, model, changed
