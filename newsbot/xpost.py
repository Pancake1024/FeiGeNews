from __future__ import annotations

import os
from dataclasses import dataclass

from newsbot.paths import app_dir

HOSTS = ("https://api.x.com", "https://api.twitter.com")


class CredentialsError(Exception):
    pass


class DependencyError(Exception):
    pass


@dataclass
class ApiError(Exception):
    status: int
    message: str
    retryable: bool

    def __post_init__(self) -> None:
        Exception.__init__(self, self.message)

    def __str__(self) -> str:
        return self.message


@dataclass(frozen=True)
class Credentials:
    client_id: str
    client_secret: str
    access_token: str
    refresh_token: str


def ensure_ready() -> None:
    """Fail before any post is attempted when the local setup cannot send."""
    load_credentials()
    try:
        import requests  # noqa: F401
    except ImportError as error:
        raise DependencyError(
            "发帖依赖还没安装。在项目目录运行：py -3 -m pip install -r requirements.txt"
        ) from error


def load_credentials() -> Credentials:
    values = {
        "client_id": _first("X_CLIENT_ID"),
        "client_secret": _first("X_CLIENT_SECRET"),
        "access_token": _first("X_ACCESS_TOKEN"),
        "refresh_token": _first("X_REFRESH_TOKEN"),
    }
    missing = [name for name, value in values.items() if not value]
    if missing:
        raise CredentialsError("还没有配齐 X 的 Client ID、Client Secret、Access Token 和 Refresh Token")
    return Credentials(**values)


def credential_flags() -> dict[str, bool]:
    return {
        "X_CLIENT_ID": bool(_first("X_CLIENT_ID")),
        "X_CLIENT_SECRET": bool(_first("X_CLIENT_SECRET")),
        "X_ACCESS_TOKEN": bool(_first("X_ACCESS_TOKEN")),
        "X_REFRESH_TOKEN": bool(_first("X_REFRESH_TOKEN")),
    }


def verify_account() -> str:
    response = _request("GET", "/2/users/me")
    payload = _json(response)
    username = ((payload.get("data") or {}).get("username") or "").strip()
    if response.status_code >= 400 or not username:
        raise _error(response, payload)
    return username


def publish(text: str, quote_tweet_id: str = "") -> str:
    body: dict[str, str] = {"text": text}
    if quote_tweet_id:
        body["quote_tweet_id"] = quote_tweet_id
    response = _request("POST", "/2/tweets", json=body)
    payload = _json(response)
    tweet_id = ((payload.get("data") or {}).get("id") or "").strip()
    if response.status_code >= 400 or not tweet_id:
        raise _error(response, payload)
    return tweet_id


def publish_item(pending: dict) -> tuple[str, str]:
    """Send the draft as one plain-text post, without a link or quote."""
    return publish(pending["text"]), "post"


def retweet(tweet_id: str) -> None:
    user_id = _my_user_id()
    response = _request("POST", f"/2/users/{user_id}/retweets", json={"tweet_id": tweet_id})
    payload = _json(response)
    if response.status_code >= 400 or not (payload.get("data") or {}).get("retweeted"):
        raise _error(response, payload)


def request_json(method: str, path: str, **kwargs) -> dict:
    response = _request(method, path, **kwargs)
    payload = _json(response)
    if response.status_code >= 400:
        raise _error(response, payload)
    return payload


def _my_user_id() -> str:
    payload = request_json("GET", "/2/users/me")
    user_id = str((payload.get("data") or {}).get("id") or "").strip()
    if not user_id:
        raise ApiError(0, "没有读到当前账号编号。", True)
    return user_id


def _already_shared(error: ApiError) -> bool:
    text = str(error).lower()
    return "duplicate" in text or "already" in text or "重复" in str(error)


def _request(method: str, path: str, *, _retry: bool = True, **kwargs):
    session = _session()
    last_error: Exception | None = None
    response = None
    for host in HOSTS:
        try:
            response = session.request(method, host + path, timeout=30, **kwargs)
            break
        except Exception as error:  # requests raises requests.RequestException
            if not _is_transport_error(error):
                raise
            last_error = error
    if response is None:
        raise ApiError(0, f"连不上 X：{last_error}", True)
    if response.status_code == 401 and _retry:
        _refresh()
        return _request(method, path, _retry=False, **kwargs)
    return response


def _session():
    try:
        import requests
    except ImportError as error:
        raise DependencyError(
            "发帖依赖还没安装。在项目目录运行：py -3 -m pip install -r requirements.txt"
        ) from error
    creds = load_credentials()
    session = requests.Session()
    session.headers["Authorization"] = f"Bearer {creds.access_token}"
    return session


def _refresh() -> None:
    try:
        import requests
    except ImportError as error:
        raise DependencyError(
            "发帖依赖还没安装。在项目目录运行：py -3 -m pip install -r requirements.txt"
        ) from error
    creds = load_credentials()
    last_error: Exception | None = None
    for host in HOSTS:
        try:
            response = requests.post(
                host + "/2/oauth2/token",
                data={
                    "grant_type": "refresh_token",
                    "refresh_token": creds.refresh_token,
                    "client_id": creds.client_id,
                },
                auth=(creds.client_id, creds.client_secret),
                timeout=30,
            )
        except Exception as error:
            if not _is_transport_error(error):
                raise
            last_error = error
            continue
        payload = _json(response)
        access = str(payload.get("access_token") or "").strip()
        refresh = str(payload.get("refresh_token") or "").strip() or creds.refresh_token
        if response.status_code >= 400 or not access:
            detail = _detail(payload) or "没有返回新令牌"
            raise CredentialsError(f"刷新令牌失败：{detail}")
        _store_tokens(access, refresh)
        return
    raise CredentialsError(f"刷新令牌时连不上 X：{last_error}")


def _store_tokens(access_token: str, refresh_token: str) -> None:
    os.environ["X_ACCESS_TOKEN"] = access_token
    os.environ["X_REFRESH_TOKEN"] = refresh_token
    path = app_dir() / ".env"
    updates = {"X_ACCESS_TOKEN": access_token, "X_REFRESH_TOKEN": refresh_token}
    raw_lines = path.read_text(encoding="utf-8-sig").splitlines() if path.exists() else []
    lines: list[str] = []
    seen: set[str] = set()
    for line in raw_lines:
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or "=" not in stripped:
            lines.append(line)
            continue
        key = stripped.split("=", 1)[0].strip()
        if key in updates:
            lines.append(f"{key}={updates[key]}")
            seen.add(key)
        else:
            lines.append(line)
    for key, value in updates.items():
        if key not in seen:
            lines.append(f"{key}={value}")
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def _json(response) -> dict:
    try:
        payload = response.json()
    except ValueError:
        return {}
    return payload if isinstance(payload, dict) else {}


def _error(response, payload: dict) -> ApiError:
    detail = _detail(payload) or (response.text or "").strip().splitlines()[:1]
    detail_text = detail if isinstance(detail, str) else " ".join(detail)
    detail_text = " ".join(detail_text.split())[:300]
    status = int(response.status_code)
    lowered = detail_text.lower()
    if "duplicate" in lowered:
        return ApiError(status, "X 认为这条内容和刚发过的重复。", False)
    if status in {401}:
        return ApiError(status, "X 拒绝了令牌。请重新生成 Access Token，并更新 Access Token 和 Refresh Token。", False)
    if status in {402, 429}:
        return ApiError(status, f"X 暂时不让发（{status}）。{detail_text}", True)
    if status == 403 and any(word in lowered for word in ("oauth", "permission", "not permitted")):
        return ApiError(
            status,
            "令牌权限不够。重新生成 Access Token 时要包含 tweet.write；导入关注还要 follows.read。",
            True,
        )
    retryable = status >= 500 or status == 0
    prefix = f"X 返回 {status}" if status else "X 没有正常返回"
    message = f"{prefix}。{detail_text}".strip()
    return ApiError(status, message, retryable)


def _detail(payload: dict) -> str:
    for key in ("detail", "title"):
        value = payload.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    errors = payload.get("errors")
    if isinstance(errors, list) and errors:
        first = errors[0]
        if isinstance(first, dict):
            message = first.get("message") or first.get("detail") or ""
            if isinstance(message, str):
                return message.strip()
    return ""


def _is_transport_error(error: Exception) -> bool:
    names = {cls.__name__ for cls in type(error).__mro__}
    return bool(names & {"RequestException", "ConnectionError", "Timeout", "SSLError"})


def _first(*names: str) -> str:
    for name in names:
        value = (os.environ.get(name) or "").strip().strip('"').strip("'")
        if value:
            return value
    return ""
