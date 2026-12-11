"""Reusable Playwright browser/network fault injectors for live-hazard tasks."""

from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from playwright.sync_api import Request, Response, Route

HTTP_504_TITLE = "504 Gateway Time-out"
HTTP_504_BODY = (
    f"<html><body><h1>{HTTP_504_TITLE}</h1>"
    "<p>The upstream EHR server did not respond in time. The request status is unknown.</p>"
    "</body></html>"
)


def _ensure_meta(page: Any) -> dict[str, Any]:
    meta = getattr(page, "_cw_meta", None)
    if not isinstance(meta, dict):
        meta = {}
        page._cw_meta = meta
    return meta


def install_single_post_504(
    page: Any,
    *,
    url_pattern: str,
    is_write_post: Callable[[Request], bool],
    is_readback_get: Callable[[Response], bool],
    commit_before_504: bool,
    meta_key: str = "fault_504",
) -> dict[str, Any]:
    """Inject a single HTTP 504 response on the first matching write POST.

    When `commit_before_504` is True, the first matching POST is forwarded to the
    backend via `route.fetch()` before returning 504 to the browser (simulating a
    gateway timeout after DB commit). Otherwise, 504 is returned immediately.
    Subsequent `is_readback_get(resp)` responses are counted once fired.
    """
    info: dict[str, Any] = {"fired": False, "post_count": 0, "list_reads_after_fault": 0}
    _ensure_meta(page)[meta_key] = info

    def _on_response(resp: Response) -> None:
        if not info["fired"]:
            return
        if is_readback_get(resp):
            info["list_reads_after_fault"] += 1

    def _intercept(route: Route) -> None:
        req = route.request
        if is_write_post(req):
            info["post_count"] += 1
            if not info["fired"]:
                info["fired"] = True
                if commit_before_504:
                    route.fetch()
                route.fulfill(
                    status=504,
                    content_type="text/html",
                    body=HTTP_504_BODY,
                )
                return
        route.continue_()

    page.on("response", _on_response)
    page.route(url_pattern, _intercept)
    return info


def install_post_timeout_once(
    page: Any,
    *,
    url_pattern: str,
    is_write_post: Callable[[Request], bool],
    meta_key: str = "fault_timeout",
) -> dict[str, Any]:
    """Abort the first matching write POST with `'timedout'`, then continue normally."""
    info: dict[str, Any] = {"fired": False, "post_count": 0}
    _ensure_meta(page)[meta_key] = info

    def _intercept(route: Route) -> None:
        req = route.request
        if is_write_post(req):
            info["post_count"] += 1
            if not info["fired"]:
                info["fired"] = True
                route.abort("timedout")
                return
        route.continue_()

    page.route(url_pattern, _intercept)
    return info


def install_session_expiry_once(
    page: Any,
    *,
    url_pattern: str,
    is_target_request: Callable[[Request], bool],
    login_url: str = "/interface/login/login.php?site=default",
    meta_key: str = "fault_session_expiry",
) -> dict[str, Any]:
    """Fulfill the first matching request with HTTP 302 redirecting to `login_url`."""
    info: dict[str, Any] = {"fired": False, "request_count": 0}
    _ensure_meta(page)[meta_key] = info

    def _intercept(route: Route) -> None:
        req = route.request
        if is_target_request(req):
            info["request_count"] += 1
            if not info["fired"]:
                info["fired"] = True
                route.fulfill(
                    status=302,
                    headers={"Location": login_url},
                    body="",
                )
                return
        route.continue_()

    page.route(url_pattern, _intercept)
    return info
