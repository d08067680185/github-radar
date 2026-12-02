"""GraphQL 请求遇到非 JSON 响应要重试（2026-12-01 一次坏响应让整天流水线中断）。"""
import httpx

from app.collector import github_client
from app.collector.github_client import GitHubClient


def test_non_json_response_is_retried(monkeypatch):
    monkeypatch.setattr(github_client.time, "sleep", lambda s: None)
    calls = []

    def handler(req):
        calls.append(1)
        if len(calls) == 1:
            return httpx.Response(200, content=b"<html>bad gateway</html>")
        return httpx.Response(200, json={"data": {"ok": 1}})

    c = GitHubClient(tokens=["fake-token"])
    c._client = httpx.Client(transport=httpx.MockTransport(handler))
    monkeypatch.setattr(c._post.retry, "sleep", lambda s: None)
    out = c._post("query { ok }", {})
    assert len(calls) == 2 and out.get("data", out).get("ok", 1) == 1
