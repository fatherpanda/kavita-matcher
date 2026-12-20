"""Local OpenAI-compatible LLM client (default LM Studio endpoint)."""
from __future__ import annotations

import json
import time
from typing import Any, Callable, Optional

DEFAULT_URL = "http://127.0.0.1:1234/v1"


class LLMError(Exception):
    pass


class LLMUnavailable(LLMError):
    """Endpoint unreachable / no single model — caller should degrade gracefully."""


def detect_model(base_url: str, timeout: float = 10.0) -> str:
    """Auto-detect model: succeed only if /models lists exactly one model."""
    import urllib.request

    req = urllib.request.Request(base_url.rstrip("/") + "/models")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8"))
    except Exception as exc:  # noqa: BLE001
        raise LLMUnavailable(f"cannot reach LLM at {base_url}: {exc}") from exc
    models = data.get("data") or []
    ids = [m.get("id") for m in models if m.get("id")]
    if len(ids) == 1:
        return ids[0]
    if not ids:
        raise LLMUnavailable(f"no models listed at {base_url}")
    raise LLMUnavailable(
        "multiple models listed, pass --llm-model explicitly: " + ", ".join(ids)
    )


class LLMClient:
    def __init__(
        self,
        base_url: str = DEFAULT_URL,
        model: Optional[str] = None,
        timeout: float = 120.0,
        transport: Optional[Callable] = None,
    ):
        """transport: callable(prompt_json_body_dict) -> parsed JSON response.
        Injected in tests to stay offline."""
        self.base_url = base_url.rstrip("/")
        self.model = model
        self.timeout = timeout
        self._transport = transport

    def _resolve_model(self) -> str:
        if not self.model:
            self.model = detect_model(self.base_url, timeout=min(self.timeout, 15.0))
        return self.model

    def chat_json(self, system: str, user: str, retries: int = 1) -> Optional[dict]:
        """Ask for strict JSON. Returns parsed dict, or None on failure."""
        body = {
            "model": self._resolve_model(),
            "temperature": 0,
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
        }
        attempt = 0
        while attempt <= retries:
            try:
                if self._transport is not None:
                    data = self._transport(body)
                else:
                    data = self._http_post(body)
                content = data["choices"][0]["message"]["content"]
                parsed = _extract_json(content)
                if parsed is not None:
                    return parsed
            except LLMUnavailable:
                raise
            except Exception:  # noqa: BLE001 - network/parse errors -> retry
                pass
            attempt += 1
            time.sleep(0.5)
        return None

    def chat_text(self, system: str, user: str, retries: int = 1) -> Optional[str]:
        """Plain-text completion. Returns content string or None."""
        body = {
            "model": self._resolve_model(),
            "temperature": 0,
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
        }
        attempt = 0
        while attempt <= retries:
            try:
                if self._transport is not None:
                    data = self._transport(body)
                else:
                    data = self._http_post(body)
                return data["choices"][0]["message"]["content"]
            except LLMUnavailable:
                raise
            except Exception:  # noqa: BLE001
                pass
            attempt += 1
            time.sleep(0.5)
        return None

    def _http_post(self, body: dict) -> dict:
        import urllib.request

        req = urllib.request.Request(
            self.base_url + "/chat/completions",
            data=json.dumps(body).encode("utf-8"),
            headers={"Content-Type": "application/json"},
        )
        with urllib.request.urlopen(req, timeout=self.timeout) as resp:
            return json.loads(resp.read().decode("utf-8"))


def _extract_json(content: str) -> Optional[dict]:
    """Pull the first JSON object out of a model reply."""
    content = content.strip()
    try:
        val = json.loads(content)
        if isinstance(val, dict):
            return val
    except Exception:  # noqa: BLE001
        pass
    start = content.find("{")
    end = content.rfind("}")
    if start != -1 and end > start:
        try:
            val = json.loads(content[start : end + 1])
            if isinstance(val, dict):
                return val
        except Exception:  # noqa: BLE001
            pass
    return None