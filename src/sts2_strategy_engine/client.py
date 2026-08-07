from __future__ import annotations

import json
import time
from dataclasses import dataclass
from typing import Any
from urllib import error, request


from .action_utils import normalize_available_actions
from .utf8_io import dumps_json


@dataclass(slots=True)
class Sts2ApiError(RuntimeError):
    status_code: int
    code: str
    message: str
    details: Any = None

    def __str__(self) -> str:
        return f"{self.code}: {self.message} (http={self.status_code})"


class Sts2Client:
    """和游戏 STS2-Agent 模组通信。"""

    def __init__(self, base_url: str, read_timeout: float = 10.0, action_timeout: float = 30.0) -> None:
        self._base_url = base_url.rstrip("/")
        self._read_timeout = read_timeout
        self._action_timeout = action_timeout

    def get_health(self) -> dict[str, Any]:
        return self._request("GET", "/health")

    def get_state(self) -> dict[str, Any]:
        return self._request("GET", "/state")

    def get_available_actions(self, state: dict[str, Any] | None = None) -> list[dict[str, Any]]:
        payload = self._request("GET", "/actions/available")
        actions = normalize_available_actions(payload.get("actions"))
        if actions or state is None:
            return actions
        for key in ("available_actions", "actions"):
            fallback = state.get(key)
            if isinstance(fallback, list) and fallback:
                return normalize_available_actions(fallback)
        return []

    def execute_action(
        self,
        action: str,
        *,
        card_index: int | None = None,
        target_index: int | None = None,
        option_index: int | None = None,
    ) -> dict[str, Any]:
        return self._request(
            "POST",
            "/action",
            payload={
                "action": action,
                "card_index": card_index,
                "target_index": target_index,
                "option_index": option_index,
                "client_context": {"source": "sts2_strategy_engine"},
            },
            is_action=True,
        )

    def _request(
        self,
        method: str,
        path: str,
        payload: dict[str, Any] | None = None,
        *,
        is_action: bool = False,
    ) -> dict[str, Any]:
        timeout = self._action_timeout if is_action else self._read_timeout
        raw_payload = None
        headers = {"Accept": "application/json; charset=utf-8"}

        if payload is not None:
            raw_payload = dumps_json(payload).encode("utf-8")
            headers["Content-Type"] = "application/json; charset=utf-8"

        http_request = request.Request(
            url=f"{self._base_url}{path}",
            method=method,
            data=raw_payload,
            headers=headers,
        )

        try:
            with request.urlopen(http_request, timeout=timeout) as response:
                return self._decode_success(response.read())
        except error.HTTPError as exc:
            raise self._build_api_error(exc.code, exc.read()) from exc
        except error.URLError as exc:
            raise Sts2ApiError(
                status_code=0,
                code="connection_error",
                message=(
                    f"连不上游戏模组 ({self._base_url})。"
                    "请确认游戏已启动且 STS2AIAgent 模组已加载。"
                ),
                details={"reason": str(exc.reason), "path": path},
            ) from exc

    @staticmethod
    def _decode_success(response_body: bytes) -> dict[str, Any]:
        payload = json.loads(response_body.decode("utf-8"))
        if not payload.get("ok", False):
            error_payload = payload.get("error", {})
            raise Sts2ApiError(
                status_code=200,
                code=error_payload.get("code", "unknown_error"),
                message=error_payload.get("message", "请求失败"),
                details=error_payload.get("details"),
            )

        data = payload.get("data")
        if not isinstance(data, dict):
            raise Sts2ApiError(
                status_code=200,
                code="invalid_response",
                message="模组返回了异常数据格式",
                details=payload,
            )
        return data

    @staticmethod
    def _build_api_error(status_code: int, response_body: bytes) -> Sts2ApiError:
        try:
            payload = json.loads(response_body.decode("utf-8"))
        except json.JSONDecodeError:
            return Sts2ApiError(
                status_code=status_code,
                code="invalid_response",
                message="模组返回了非 JSON 错误",
            )

        error_payload = payload.get("error", {})
        return Sts2ApiError(
            status_code=status_code,
            code=error_payload.get("code", "unknown_error"),
            message=error_payload.get("message", "请求失败"),
            details=error_payload.get("details"),
        )

    def wait_until_ready(self, timeout: float = 60.0) -> None:
        deadline = time.monotonic() + timeout
        last_error: Exception | None = None

        while time.monotonic() < deadline:
            try:
                self.get_health()
                return
            except Sts2ApiError as exc:
                last_error = exc
                time.sleep(1.0)

        raise TimeoutError(f"等待游戏模组超时: {last_error}")
