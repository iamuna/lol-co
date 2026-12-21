"""Local text generation through Ollama.

in_game=True keeps the model off the graphics card and on a few CPU threads;
otherwise Ollama places it on the GPU. Functions report failure by return value
and never raise; last_error says what went wrong.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import threading
import time
import urllib.error
import urllib.request

BASE_URL = "http://127.0.0.1:11434"
MODELS = ("qwen3:8b", "qwen2.5:7b")  # in order of preference

GAME_THREADS = 4  # of 8 cores
GAME_CONTEXTS = (2048, 4096)
GPU_CONTEXTS = (4096, 8192)
GAME_KEEP_ALIVE = "20s"
GPU_KEEP_ALIVE = "60s"

last_error: str | None = None

_opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))  # loopback: no proxy
_lock = threading.Lock()  # one generation at a time
_cancels = 0  # raised by unload() so a running generation stops
_server: subprocess.Popen | None = None


class _Failed(Exception):
    """A request that could not be completed, with a readable reason."""


class _Stop(_Failed):
    """Out of time or cancelled: trying another model makes no sense."""


def _open(path: str, body: dict | None, timeout: float):
    data = None if body is None else json.dumps(body).encode("utf-8")
    request = urllib.request.Request(BASE_URL + path, data=data,
                                     headers={"Content-Type": "application/json"})
    try:
        return _opener.open(request, timeout=max(0.1, timeout))
    except urllib.error.HTTPError as e:
        with e:
            detail = e.read(500).decode("utf-8", "replace")
        raise _Failed(f"Ollama answered HTTP {e.code}: {detail}") from e


def _call(path: str, body: dict | None = None, timeout: float = 5.0) -> dict:
    with _open(path, body, timeout) as response:
        result = json.load(response)
    if not isinstance(result, dict):
        raise _Failed("unexpected answer from Ollama")
    return result


def _reason(e: Exception) -> str:
    if isinstance(e, urllib.error.URLError) and isinstance(e.reason, Exception):
        e = e.reason
    if isinstance(e, ConnectionRefusedError):
        return "the Ollama server is not running (nothing answers on 127.0.0.1:11434)"
    if isinstance(e, TimeoutError):
        return "Ollama did not answer in time"
    return str(e) or type(e).__name__


def _installed() -> list[str]:
    names = {m.get("name") for m in _call("/api/tags").get("models") or []}
    return [m for m in MODELS if m in names]


def _loaded() -> dict[str, int]:
    """Our models now in memory, with the bytes of VRAM each one uses."""
    running = _call("/api/ps").get("models") or []
    return {m["name"]: int(m.get("size_vram") or 0)
            for m in running if m.get("name") in MODELS}


def _unload(models, timeout: float = 15.0) -> bool:
    """Ask Ollama to drop these models and wait until they are gone."""
    deadline = time.monotonic() + timeout
    for model in models:
        _call("/api/generate", {"model": model, "keep_alive": 0, "stream": False}, timeout)
    while set(models) & set(_loaded()):
        if time.monotonic() > deadline:
            return False
        time.sleep(0.2)
    return True


def available() -> tuple[bool, str]:
    """(True, model name) or (False, reason)."""
    try:
        models = _installed()
    except Exception as e:
        return False, _reason(e)
    if not models:
        return False, "Ollama is running but none of these models is installed: " + ", ".join(MODELS)
    return True, models[0]


def ensure_server(timeout: float = 30.0) -> tuple[bool, str]:
    """Start a hidden `ollama serve` if no server answers. Same result as available()."""
    global _server
    try:
        _call("/api/version")
        return available()
    except Exception:
        pass
    exe = shutil.which("ollama") or os.path.join(
        os.environ.get("LOCALAPPDATA", ""), "Programs", "Ollama", "ollama.exe")
    if not os.path.isfile(exe):
        return False, "the Ollama server is not running and ollama.exe was not found"
    if _server is None or _server.poll() is not None:
        # Below-normal priority is inherited by the model process: the game goes first.
        flags = (getattr(subprocess, "CREATE_NO_WINDOW", 0)
                 | getattr(subprocess, "BELOW_NORMAL_PRIORITY_CLASS", 0))
        try:
            _server = subprocess.Popen(
                [exe, "serve"], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL, creationflags=flags,
                env={**os.environ, "OLLAMA_HOST": "127.0.0.1:11434"})
        except OSError as e:
            return False, f"could not start ollama serve: {e}"
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            _call("/api/version", timeout=2)
            return available()
        except Exception:
            if _server.poll() is not None:
                return False, f"ollama serve stopped at once (exit code {_server.returncode})"
            time.sleep(0.3)
    return False, "ollama serve was started but does not answer yet"


def stop_server() -> None:
    """Stop the server if ensure_server() started it. Any other server is left alone."""
    global _server
    server, _server = _server, None
    if server is None or server.poll() is not None:
        return
    unload()  # first, so no model process is left behind
    try:
        server.terminate()
        server.wait(10)
    except (OSError, subprocess.TimeoutExpired):
        pass


def unload() -> bool:
    """Free our models from memory, stopping a generation in progress.

    True if none is left loaded (also when no server is running).
    """
    global last_error, _cancels
    _cancels += 1
    try:
        return _unload(list(_loaded()))
    except Exception as e:
        if isinstance(getattr(e, "reason", None), ConnectionRefusedError):
            return True
        last_error = _reason(e)
        return False


def _strip_thinking(text: str) -> str:
    text = re.sub(r"<think>.*?</think>", "", text, flags=re.S | re.I)
    text = re.split(r"</think>", text, flags=re.I)[-1]
    return re.split(r"<think>", text, flags=re.I)[0].strip()


def _to_last_sentence(text: str) -> str:
    """Drop a sentence cut off by the token limit, if a whole one precedes it."""
    ends = [m.end() for m in re.finditer(r"[.!?][\"')\]]*(?=\s|$)", text)]
    return text[:ends[-1]] if ends else text


def _options(prompt: str, system: str, in_game: bool, max_tokens: int) -> dict:
    # Ollama silently cuts prompts that do not fit, so estimate high and refuse instead.
    needed = (len(prompt) + len(system)) / 2.5 + max_tokens + 64
    for size in GAME_CONTEXTS if in_game else GPU_CONTEXTS:
        if needed <= size:
            break
    else:
        raise _Stop(f"prompt too long (about {needed:.0f} tokens, limit {size})")
    options = {"num_ctx": size, "num_predict": max_tokens, "temperature": 0.4}
    if in_game:
        options.update(num_gpu=0, num_thread=GAME_THREADS)
    return options


def _run(model: str, prompt: str, system: str, in_game: bool, options: dict,
         deadline: float, ticket: int) -> str:
    def left() -> float:
        if _cancels != ticket:
            raise _Stop("cancelled by unload()")
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise _Stop("generation took too long")
        return remaining

    # A model already loaded keeps its place, so clear it if that place is wrong.
    wrong = [m for m, vram in _loaded().items() if m != model or (vram > 0) == in_game]
    if wrong and not _unload(wrong, min(15.0, left())) and in_game:
        raise _Stop("could not free the graphics card")

    keep = GAME_KEEP_ALIVE if in_game else GPU_KEEP_ALIVE
    body = {"model": model, "options": options, "keep_alive": keep}
    if in_game:
        # Load only, then check that it really stayed off the GPU before working.
        _call("/api/generate", {**body, "stream": False}, left())
        if _loaded().get(model, 0) > 0:
            _unload([model])
            raise _Stop("the model went to the graphics card despite in_game")

    body.update(stream=True, messages=(
        [{"role": "system", "content": system}] if system else [])
        + [{"role": "user", "content": prompt}])
    if model.startswith("qwen3"):
        body["think"] = False
    parts: list[str] = []
    with _open("/api/chat", body, left()) as response:
        for line in response:
            left()  # leaving the block closes the connection, which stops Ollama
            piece = json.loads(line)
            if piece.get("error"):
                raise _Failed(f"Ollama: {piece['error']}")
            parts.append((piece.get("message") or {}).get("content") or "")
            if piece.get("done"):
                text = _strip_thinking("".join(parts))
                if piece.get("done_reason") == "length":
                    text = _to_last_sentence(text)
                if not text:
                    raise _Failed("the model returned no text")
                return text
    raise _Failed("the answer was cut off")


def generate(prompt: str, system: str = "", in_game: bool = False,
             max_tokens: int = 300, timeout: float = 120) -> str | None:
    """Generate text, or None on any failure (see last_error)."""
    global last_error
    ticket = _cancels
    locked = False
    try:
        deadline = time.monotonic() + timeout
        locked = _lock.acquire(timeout=max(0.0, timeout))
        if not locked:
            raise _Stop("another generation is still running")
        options = _options(prompt, system, in_game, max_tokens)
        models = _installed()
        if not models:
            raise _Stop("no suitable model is installed")
        for i, model in enumerate(models):
            try:
                text = _run(model, prompt, system, in_game, options, deadline, ticket)
                last_error = None
                return text
            except _Stop:
                raise
            except _Failed:
                if i == len(models) - 1:
                    raise
    except Exception as e:
        last_error = _reason(e)
    finally:
        if locked:
            _lock.release()
    return None
