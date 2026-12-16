"""Minimal llama-server client: start a local server, wait for it, ask for a grammar-constrained reply.

Standard library only. Uses the OpenAI-style /v1/chat/completions endpoint, so llama-server applies
the model's own chat template; the GBNF goes in the request's "grammar" field.
"""
from __future__ import annotations

import json
import shutil
import socket
import subprocess
import tempfile
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path


class ServerError(RuntimeError):
    pass


@dataclass
class Completion:
    text: str
    finish_reason: str
    seconds: float
    prompt_tokens: int
    cached_tokens: int
    completion_tokens: int


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _get(url: str, timeout: float) -> int:
    try:
        with urllib.request.urlopen(url, timeout=timeout) as r:
            return r.status
    except urllib.error.HTTPError as e:
        return e.code


class LocalServer:
    """Runs llama-server for the lifetime of a `with` block and yields its base URL."""

    def __init__(self, model: Path, ctx: int, port: int = 0, binary: str = "llama-server",
                 startup_timeout: float = 120.0) -> None:
        self.model, self.ctx, self.binary = model, ctx, binary
        self.port = port or _free_port()
        self.startup_timeout = startup_timeout
        self.proc: subprocess.Popen | None = None
        self.log_path: Path | None = None

    def __enter__(self) -> str:
        exe = shutil.which(self.binary)
        if exe is None:
            raise ServerError(f"'{self.binary}' not found on PATH (brew install llama.cpp)")
        if not self.model.is_file():
            raise ServerError(f"model file not found: {self.model}")
        log = tempfile.NamedTemporaryFile(prefix="llama-server-", suffix=".log", delete=False)
        self.log_path = Path(log.name)
        # -np 1: one slot, so every request reuses the cached system prompt + examples.
        cmd = [exe, "-m", str(self.model), "--host", "127.0.0.1", "--port", str(self.port),
               "-c", str(self.ctx), "-np", "1", "--no-webui"]
        self.proc = subprocess.Popen(cmd, stdout=log, stderr=subprocess.STDOUT)
        log.close()
        url = f"http://127.0.0.1:{self.port}"
        try:
            self._wait_ready(url)
        except BaseException:
            self._stop(keep_log=True)
            raise
        return url

    def __exit__(self, *exc: object) -> None:
        self._stop(keep_log=exc[0] is not None and exc[0] is not KeyboardInterrupt)

    def _wait_ready(self, url: str) -> None:
        deadline = time.monotonic() + self.startup_timeout
        while time.monotonic() < deadline:
            if self.proc is not None and self.proc.poll() is not None:
                raise ServerError(f"llama-server exited with code {self.proc.returncode}\n{self._log_tail()}")
            try:
                if _get(url + "/health", timeout=2) == 200:
                    return
            except OSError:
                pass  # not listening yet
            time.sleep(0.25)
        raise ServerError(f"llama-server not ready after {self.startup_timeout:.0f} s\n{self._log_tail()}")

    def _log_tail(self, lines: int = 15) -> str:
        if self.log_path is None or not self.log_path.exists():
            return ""
        tail = self.log_path.read_text(errors="replace").splitlines()[-lines:]
        return f"last lines of {self.log_path}:\n  " + "\n  ".join(tail)

    def _stop(self, keep_log: bool) -> None:
        if self.proc is not None and self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                self.proc.wait()
        if self.log_path is not None and not keep_log:
            self.log_path.unlink(missing_ok=True)


class Client:
    def __init__(self, base_url: str, timeout: float = 120.0) -> None:
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout

    def check(self) -> None:
        try:
            status = _get(self.base_url + "/health", timeout=5)
        except OSError as e:
            raise ServerError(f"cannot reach llama-server at {self.base_url}: {e}") from e
        if status != 200:
            raise ServerError(f"llama-server at {self.base_url} is not ready (HTTP {status})")

    def chat(self, messages: list[dict], grammar: str | None, max_tokens: int,
             temperature: float, seed: int) -> Completion:
        body: dict = {"messages": messages, "max_tokens": max_tokens, "temperature": temperature,
                      "seed": seed, "cache_prompt": True,
                      # Qwen3-style templates: answer without a <think> block (the grammar forbids one
                      # anyway; this puts the empty block the model was trained with in the prompt).
                      # Templates without this variable ignore it.
                      "chat_template_kwargs": {"enable_thinking": False}}
        if grammar is not None:
            body["grammar"] = grammar
        request = urllib.request.Request(self.base_url + "/v1/chat/completions",
                                         data=json.dumps(body).encode("utf-8"),
                                         headers={"Content-Type": "application/json"})
        start = time.perf_counter()
        try:
            with urllib.request.urlopen(request, timeout=self.timeout) as r:
                reply = json.load(r)
        except urllib.error.HTTPError as e:
            raise ServerError(f"HTTP {e.code}: {e.read().decode('utf-8', 'replace')[:500]}") from e
        except OSError as e:
            raise ServerError(f"request to {self.base_url} failed: {e}") from e
        seconds = time.perf_counter() - start
        choice = reply["choices"][0]
        usage = reply.get("usage", {})
        message = choice["message"]
        # Some GGUFs (e.g. Ollama's qwen3:4b) have a template that makes llama-server file the whole
        # reply under reasoning_content even with enable_thinking off; the grammar's JSON is still the reply.
        return Completion(
            text=(message.get("content") or message.get("reasoning_content") or "").strip(),
            finish_reason=choice.get("finish_reason", ""),
            seconds=seconds,
            prompt_tokens=usage.get("prompt_tokens", 0),
            cached_tokens=(usage.get("prompt_tokens_details") or {}).get("cached_tokens", 0),
            completion_tokens=usage.get("completion_tokens", 0),
        )
