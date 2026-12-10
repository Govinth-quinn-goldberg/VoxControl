"""Local HTTP client for communicating with the Ollama API (127.0.0.1:11434)."""

from __future__ import annotations

from typing import Any

import httpx


class OllamaError(Exception):
    """Base error for Ollama communication failures."""


class OllamaConnectionError(OllamaError):
    """Raised when the local Ollama server is unreachable."""


class OllamaTimeoutError(OllamaError):
    """Raised when an Ollama request exceeds the configured timeout."""


class OllamaModelError(OllamaError):
    """Raised when Ollama returns an HTTP error or missing model."""


class OllamaClient:
    """Thin synchronous client for Ollama's local REST API."""

    def __init__(
        self,
        base_url: str = "http://127.0.0.1:11434",
        model: str = "llama3.2:3b",
        timeout_seconds: float = 30.0,
        http_client: httpx.Client | None = None,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.model = model
        self.timeout_seconds = timeout_seconds
        self._external_client = http_client

    def _get_client(self) -> httpx.Client:
        if self._external_client is not None:
            return self._external_client
        return httpx.Client(base_url=self.base_url, timeout=self.timeout_seconds)

    def check_health(self) -> tuple[bool, list[str]]:
        """Check if Ollama is reachable and return installed model names."""
        client = self._get_client()
        should_close = self._external_client is None
        try:
            response = client.get("/api/tags")
            response.raise_for_status()
            data = response.json()
            models = [m.get("name", "") for m in data.get("models", []) if isinstance(m, dict)]
            return True, models
        except httpx.TimeoutException as exc:
            raise OllamaTimeoutError(f"Timed out connecting to Ollama at {self.base_url}") from exc
        except httpx.ConnectError as exc:
            raise OllamaConnectionError(
                f"Could not connect to Ollama at {self.base_url}. Is Ollama running?"
            ) from exc
        except httpx.HTTPError as exc:
            raise OllamaModelError(f"Ollama HTTP error: {exc}") from exc
        finally:
            if should_close:
                client.close()

    def chat_json(
        self,
        system_prompt: str,
        user_prompt: str,
        json_schema: dict[str, Any],
    ) -> str:
        """Send a chat request to Ollama expecting a structured JSON response string."""
        payload = {
            "model": self.model,
            "stream": False,
            "format": json_schema,
            "options": {"temperature": 0},
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
        }

        client = self._get_client()
        should_close = self._external_client is None
        try:
            response = client.post("/api/chat", json=payload)
            if response.status_code == 404:
                raise OllamaModelError(
                    f"Model {self.model!r} was not found in Ollama. Run: ollama pull {self.model}"
                )
            response.raise_for_status()
            data = response.json()
        except httpx.TimeoutException as exc:
            raise OllamaTimeoutError(
                f"Ollama timed out after {self.timeout_seconds}s using model {self.model!r}."
            ) from exc
        except httpx.ConnectError as exc:
            raise OllamaConnectionError(
                f"Could not connect to Ollama at {self.base_url}. Is Ollama running?"
            ) from exc
        except OllamaModelError:
            raise
        except httpx.HTTPError as exc:
            raise OllamaModelError(f"Ollama request failed: {exc}") from exc
        except ValueError as exc:
            raise OllamaModelError(f"Invalid JSON envelope from Ollama API: {exc}") from exc
        finally:
            if should_close:
                client.close()

        message = data.get("message")
        if not isinstance(message, dict) or not isinstance(message.get("content"), str):
            raise OllamaModelError("Ollama API response missing message.content string.")
        return message["content"]
