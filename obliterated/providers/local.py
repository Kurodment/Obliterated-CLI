"""Local models through Ollama (11434) or LM Studio (1234). Streams tokens; loopback only."""
from __future__ import annotations

import http.client
import json
import queue
import socket
import subprocess
import threading
import time
from pathlib import Path
from urllib.parse import urlsplit
from urllib.error import HTTPError, URLError
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request as HttpRequest, build_opener

from .. import config
from ..bus import Stream
from ..procs import NO_WINDOW, Jobs
from .base import ProviderError, Reply, Request

OLLAMA = "http://127.0.0.1:11434/api/"
STUDIO = "http://127.0.0.1:1234/v1/"
DEFAULT_CTX = 4096  # only used to budget the history we send


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


_opener = build_opener(ProxyHandler({}), _NoRedirect())


def _open(url: str, payload: dict | None = None, timeout: float = 4):
    body = json.dumps(payload).encode("utf-8") if payload is not None else None
    return _opener.open(HttpRequest(url, data=body, headers={"Content-Type": "application/json"}), timeout=timeout)


def _error(exc: Exception, studio: bool) -> ProviderError:
    if isinstance(exc, HTTPError):
        try:
            detail = json.load(exc).get("error")
        except (ValueError, OSError):
            detail = None
        if isinstance(detail, dict):
            detail = detail.get("message")
        return ProviderError(detail or f"{'LM Studio' if studio else 'Ollama'} HTTP {exc.code}")
    if studio:
        return ProviderError("LM Studio yerel sunucusu 1234 portunda yanıt vermedi.")
    return ProviderError("Ollama yanıt vermedi. Ollama kurulu ve açık mı?")


def get_json(endpoint: str, studio: bool = False) -> dict:
    try:
        with _open((STUDIO if studio else OLLAMA) + endpoint) as response:
            return json.load(response)
    except (HTTPError, URLError, TimeoutError, ConnectionError) as exc:
        raise _error(exc, studio) from exc


def ollama_running() -> bool:
    try:
        get_json("version")
        return True
    except ProviderError:
        return False


def start_ollama(wait: float = 30) -> bool:
    """Start Ollama when it is installed but not running.

    Prefers the official tray app, which runs the server without windows. The fallback `ollama serve` gets a
    hidden console (CREATE_NO_WINDOW, *not* DETACHED_PROCESS): a detached server has no console, so every
    helper it spawns (GPU discovery, model runners) opens its own flashing console window."""
    if ollama_running():
        return True
    exe = config.find_ollama()
    if not exe:
        return False
    tray = exe.parent / "ollama app.exe"
    if tray.exists():
        subprocess.Popen([str(tray)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL)
    else:
        subprocess.Popen([str(exe), "serve"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                         stdin=subprocess.DEVNULL, creationflags=NO_WINDOW)
    deadline = time.monotonic() + wait
    while time.monotonic() < deadline:
        if ollama_running():
            return True
        time.sleep(0.5)
    return False


def installed() -> list[str]:
    """Models registered on disk, read without the Ollama server."""
    folder = Path.home() / ".ollama/models/manifests"
    result = []
    for file in folder.glob("**/*"):
        if not file.is_file():
            continue
        parts = file.relative_to(folder).parts
        if len(parts) < 3:
            continue
        prefix = parts[:-1]
        if prefix[0] == "registry.ollama.ai":
            prefix = prefix[1:]
            if prefix and prefix[0] == "library":
                prefix = prefix[1:]
        result.append("/".join(prefix) + ":" + parts[-1])
    return sorted(result)


def ollama_models() -> list[str]:
    return [m["name"] for m in get_json("tags").get("models", [])
            if m.get("name") and not m.get("remote_host") and not m["name"].endswith((":cloud", "-cloud"))]


def studio_models() -> list[str]:
    return ["LM/" + m["id"] for m in get_json("models", studio=True).get("data", []) if m.get("id")]


_END = object()


def _post(url: str, payload: dict, studio: bool, holder: dict, cancel: threading.Event):
    """POST with http.client so the socket is reachable for an abort even while waiting for headers."""
    if cancel.is_set():
        raise _Cancelled()
    parts = urlsplit(url)
    conn = http.client.HTTPConnection(parts.hostname, parts.port, timeout=600)
    holder["conn"] = conn
    holder.pop("socket", None)
    response = None
    try:
        conn.connect()
        # getresponse() detaches conn.sock for HTTP/1.0 and Connection: close responses.
        # Keep the socket itself reachable through both the header and body reads.
        holder["socket"] = conn.sock
        if cancel.is_set():
            raise _Cancelled()
        conn.request("POST", parts.path, body=json.dumps(payload).encode("utf-8"),
                     headers={"Content-Type": "application/json"})
        response = conn.getresponse()
        if response.status >= 300:
            raw = response.read()
            try:
                detail = json.loads(raw).get("error")
            except ValueError:
                detail = None
            if isinstance(detail, dict):
                detail = detail.get("message")
            raise ProviderError(str(detail or f"{'LM Studio' if studio else 'Ollama'} HTTP {response.status}"))
        return response
    except BaseException as exc:
        if response is not None:
            response.close()
        conn.close()
        if isinstance(exc, OSError):
            raise _error(URLError(exc), studio) from exc
        raise


class _Cancelled(Exception):
    pass


def _abort(holder: dict) -> None:
    """Abort a read blocked in another thread. On Windows neither shutdown() nor close() wakes it (close is
    deferred while the response's makefile holds the socket), so the handle is detached and closed directly."""
    with holder.setdefault("lock", threading.Lock()):
        sock = holder.get("socket")  # kept by _post: http.client drops conn.sock for will-close responses
        if sock is None or holder.get("aborted"):
            return
        holder["aborted"] = True
        try:
            fd = sock.detach()
            if fd is not None and fd >= 0:
                socket.socket(fileno=fd).close()
        except OSError:
            pass


WAIT_NOTES = ((15, "model yükleniyor veya istemi işliyor…"),
              (90, "hâlâ ilk kelime yok. GPU belleği dolu olabilir: model ekran kartına sığmayınca Windows taşan kısmı "
                   "sistem RAM'ine iter ve her şey çok yavaşlar. GPU kullanan uygulamaları kapat, daha küçük bir model "
                   "veya quant seç ya da Ctrl+X ile durdur."))


def _lines(url: str, payload: dict, studio: bool, jobs: Jobs, actor: str, on_wait=None):
    """Yield response lines. The blocking HTTP work runs in a helper thread so a stop request takes
    effect within ~0.2 s; _abort() closes the socket handle, which interrupts header and body reads."""
    box: queue.Queue = queue.Queue(maxsize=512)
    cancel = threading.Event()
    holder: dict = {}

    def put(item) -> bool:
        while not cancel.is_set():
            try:
                box.put(item, timeout=0.2)
                return True
            except queue.Full:
                continue
        return False

    def reader() -> None:
        response = None
        try:
            try:
                response = _post(url, payload, studio, holder, cancel)
            except ProviderError as error:
                if studio or "think" not in str(error).lower() or cancel.is_set():
                    raise
                payload.pop("think", None)  # models without a thinking switch
                response = _post(url, payload, studio, holder, cancel)
            while not cancel.is_set():
                raw = response.readline()
                if not raw:
                    put(_END)
                    return
                if not put(raw.decode("utf-8", "replace").strip()):
                    return
        except _Cancelled:
            pass
        except BaseException as exc:  # handed to the consumer
            if not cancel.is_set():
                put(exc)
        finally:
            if response is not None:
                response.close()
            conn = holder.get("conn")
            if conn is not None:
                try:
                    conn.close()
                except Exception:
                    pass

    thread = threading.Thread(target=reader, daemon=True, name="obliterated-local-reader")
    thread.start()
    started = time.monotonic()
    notes = list(WAIT_NOTES)
    try:
        while True:
            jobs.check(actor)
            try:
                item = box.get(timeout=0.2)
            except queue.Empty:
                if on_wait and notes and time.monotonic() - started >= notes[0][0]:
                    on_wait(notes.pop(0)[1])
                continue
            notes = []  # data is flowing
            if item is _END:
                return
            if isinstance(item, BaseException):
                if isinstance(item, ProviderError):
                    raise item
                raise ProviderError(f"Yerel model akışı kesildi: {item}") from item
            yield item
    finally:
        cancel.set()
        _abort(holder)  # wakes getresponse/readline; the reader owns and closes the response
        thread.join(timeout=1)


def trim_history(history: list[dict], ctx: int, keep: int = 24) -> list[dict]:
    """Keep the newest messages that fit roughly in half of the context window (~3 chars per token)."""
    budget = ctx * 3 // 2
    kept: list[dict] = []
    for message in reversed(history[-keep:]):
        budget -= len(message.get("content", ""))
        if budget < 0 and kept:
            break
        kept.append(message)
    return kept[::-1]


def offload_note(model: str) -> str:
    """Return a warning when Ollama could not put the whole model on the GPU."""
    try:
        for entry in get_json("ps").get("models", []):
            if entry.get("name") == model and entry.get("size") and entry.get("size_vram") is not None:
                share = 1 - entry["size_vram"] / entry["size"]
                if share > 0.02:
                    return f"modelin %{share * 100:.0f} kadarı GPU'ya sığmadı ve işlemcide çalışıyor; yavaş olabilir"
    except (ProviderError, ValueError, TypeError, ZeroDivisionError):
        pass
    return ""


class Local:
    name = "Yerel"

    def __init__(self, ctx: int = 0) -> None:
        self.ctx = ctx  # 0: let Ollama size the context to the free GPU memory

    def available(self) -> bool:
        return bool(installed()) or ollama_running()

    def run(self, request: Request, stream: Stream, jobs: Jobs) -> Reply:
        if not request.model:
            raise ProviderError("Yerel model seçilmedi. /model ile seç.")
        studio = request.model.startswith("LM/")
        messages = ([{"role": "system", "content": request.system}] if request.system else [])
        messages += trim_history(request.history, self.ctx or DEFAULT_CTX) + [{"role": "user", "content": request.prompt}]
        if studio:
            url = STUDIO + "chat/completions"
            payload = {"model": request.model[3:], "messages": messages, "stream": True,
                       "stream_options": {"include_usage": True}}
        else:
            if not ollama_running():
                stream.tool("Ollama başlatılıyor…")
                if not start_ollama():
                    raise ProviderError("Ollama başlatılamadı. Ollama uygulamasını açıp tekrar dene.")
            url = OLLAMA + "chat"
            payload = {"model": request.model, "messages": messages, "stream": True, "keep_alive": "5m", "think": False}
            if self.ctx:  # only when the user asked for one (/ayar yerel ctx N); otherwise Ollama fits it to VRAM
                payload["options"] = {"num_ctx": self.ctx}
        usage: dict = {}
        checked = studio
        for line in _lines(url, payload, studio, jobs, self.name, on_wait=stream.tool):
            if studio:
                if not line.startswith("data:") or line.endswith("[DONE]"):
                    continue
                chunk = json.loads(line[5:])
                for choice in chunk.get("choices", []):
                    stream.delta((choice.get("delta") or {}).get("content") or "")
                if chunk.get("usage"):
                    usage = {"input_tokens": chunk["usage"].get("prompt_tokens", 0),
                             "output_tokens": chunk["usage"].get("completion_tokens", 0)}
            elif line:
                chunk = json.loads(line)
                if chunk.get("error"):
                    raise ProviderError(str(chunk["error"]))
                if not checked:
                    checked = True
                    note = offload_note(request.model)
                    if note:
                        stream.tool(note)
                stream.delta((chunk.get("message") or {}).get("content") or "")
                if chunk.get("done"):
                    usage = {"input_tokens": chunk.get("prompt_eval_count", 0),
                             "output_tokens": chunk.get("eval_count", 0)}
        text = "".join(stream.text).strip()
        if not text:
            raise ProviderError("Yerel model boş yanıt verdi.")
        return Reply(text, usage)

    def complete(self, model: str, prompt: str, jobs: Jobs, system: str = "") -> str:
        """Non-streamed helper for router/summary calls."""
        from ..bus import Bus
        silent = Bus().stream(self.name)
        return self.run(Request(prompt=prompt, cwd=config.DATA, model=model, system=system), silent, jobs).text
