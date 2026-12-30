"""Local remote-control API: add, list, pause, resume and remove downloads over HTTP.

For scripts and other programs on the same computer. It listens on 127.0.0.1 only, every request
needs the token from Settings (`Authorization: Bearer <token>` or `X-API-Key: <token>`), and
requests that name another host (DNS rebinding) are refused.

    GET    /api/v1/status
    GET    /api/v1/downloads
    GET    /api/v1/downloads/{id}
    POST   /api/v1/downloads              {"url": "...", "filename": "", "dest_dir": "", "start": true}
    POST   /api/v1/downloads/{id}/pause
    POST   /api/v1/downloads/{id}/resume
    DELETE /api/v1/downloads/{id}         ?delete_file=1
"""

from __future__ import annotations

import hmac
import logging
import secrets
from typing import TYPE_CHECKING, Any

from aiohttp import web

from .download import DownloadTask, Status

if TYPE_CHECKING:
    from .manager import DownloadManager

log = logging.getLogger("idm.engine.api")
LOCAL_HOSTS = ("127.0.0.1", "localhost", "[::1]")


def new_token() -> str:
    return secrets.token_urlsafe(24)


def task_json(task: DownloadTask) -> dict[str, Any]:
    return {
        "id": task.id,
        "filename": task.filename,
        "url": task.origin or task.url,
        "kind": task.kind,
        "status": task.status.value,
        "size": task.size,
        "downloaded": task.size if task.status == Status.COMPLETED and task.size else task.downloaded,
        "progress": task.progress,
        "speed": task.speed if task.status == Status.DOWNLOADING else 0.0,
        "eta": task.eta,
        "path": str(task.final_path),
        "queue": task.queue,
        "description": task.description,
        "error": task.error,
        "created_at": task.created_at,
        "completed_at": task.completed_at,
    }


def _error(status: int, message: str) -> web.Response:
    return web.json_response({"ok": False, "error": message}, status=status)


class ApiServer:
    def __init__(self, manager: DownloadManager, port: int, token: str) -> None:
        self.manager = manager
        self.port = port
        self.token = token
        self._runner: web.AppRunner | None = None

    async def start(self) -> None:
        app = web.Application(middlewares=[self._guard], client_max_size=64 * 1024)
        app.router.add_get("/api/v1/status", self._status)
        app.router.add_get("/api/v1/downloads", self._list)
        app.router.add_post("/api/v1/downloads", self._add)
        app.router.add_get("/api/v1/downloads/{id}", self._get)
        app.router.add_delete("/api/v1/downloads/{id}", self._remove)
        app.router.add_post("/api/v1/downloads/{id}/pause", self._pause)
        app.router.add_post("/api/v1/downloads/{id}/resume", self._resume)
        self._runner = web.AppRunner(app, access_log=None)
        await self._runner.setup()
        site = web.TCPSite(self._runner, "127.0.0.1", self.port)
        await site.start()
        if self.port == 0 and self._runner.addresses:
            self.port = int(self._runner.addresses[0][1])

    async def stop(self) -> None:
        if self._runner is not None:
            await self._runner.cleanup()
            self._runner = None

    # ----------------------------------------------------------------- guard
    @web.middleware
    async def _guard(self, request: web.Request, handler):
        host = (request.headers.get("Host") or "").rsplit(":", 1)[0].lower()
        if host not in LOCAL_HOSTS:
            return _error(403, "this API only answers to requests made to 127.0.0.1")
        given = request.headers.get("X-API-Key", "")
        auth = request.headers.get("Authorization", "")
        if auth.lower().startswith("bearer "):
            given = auth[7:].strip()
        if not self.token or not hmac.compare_digest(given.encode(), self.token.encode()):
            return _error(401, "missing or wrong API token")
        try:
            return await handler(request)
        except web.HTTPException:
            raise
        except Exception as exc:  # noqa: BLE001 - a script must get a JSON answer, not a dropped connection
            log.warning("API %s %s failed: %s", request.method, request.path, exc)
            return _error(400, f"{type(exc).__name__}: {exc}")

    def _task(self, request: web.Request) -> DownloadTask:
        task = self.manager.tasks.get(request.match_info["id"])
        if task is None:
            raise web.HTTPNotFound(text='{"ok": false, "error": "no such download"}', content_type="application/json")
        return task

    # -------------------------------------------------------------- handlers
    async def _status(self, _request: web.Request) -> web.Response:
        from .. import __version__

        tasks = list(self.manager.tasks.values())
        active = [t for t in tasks if t.status == Status.DOWNLOADING]
        return web.json_response(
            {
                "ok": True,
                "version": __version__,
                "downloading": len(active),
                "queued": sum(1 for t in tasks if t.status == Status.QUEUED),
                "total": len(tasks),
                "speed": sum(t.speed for t in active),
            }
        )

    async def _list(self, request: web.Request) -> web.Response:
        wanted = request.query.get("status", "")
        tasks = [t for t in self.manager.tasks.values() if not wanted or t.status.value == wanted]
        return web.json_response({"ok": True, "downloads": [task_json(t) for t in tasks]})

    async def _get(self, request: web.Request) -> web.Response:
        return web.json_response({"ok": True, "download": task_json(self._task(request))})

    async def _add(self, request: web.Request) -> web.Response:
        try:
            body = await request.json()
        except ValueError:
            return _error(400, "the request body must be JSON")
        if not isinstance(body, dict):
            return _error(400, "the request body must be a JSON object")
        url = str(body.get("url") or "").strip()
        if not url.lower().startswith(("http://", "https://", "ftp://", "magnet:")):
            return _error(400, "'url' must be an http(s), ftp or magnet link")
        headers = {str(k): str(v) for k, v in (body.get("headers") or {}).items()} if body.get("headers") else None
        task = await self.manager._add_smart(
            url,
            str(body.get("dest_dir") or "") or None,
            str(body.get("filename") or "") or None,
            headers,
            str(body.get("referrer") or ""),
            str(body.get("kind") or "auto"),
            bool(body.get("start", True)),
        )
        return web.json_response({"ok": True, "download": task_json(task)}, status=201)

    async def _pause(self, request: web.Request) -> web.Response:
        task = self._task(request)
        await self.manager._pause_task(task.id)
        return web.json_response({"ok": True, "download": task_json(task)})

    async def _resume(self, request: web.Request) -> web.Response:
        task = self._task(request)
        await self.manager._start_task(task.id)
        return web.json_response({"ok": True, "download": task_json(task)})

    async def _remove(self, request: web.Request) -> web.Response:
        task = self._task(request)
        delete_file = request.query.get("delete_file", "") in ("1", "true", "yes")
        await self.manager._remove_task(task.id, delete_file)
        return web.json_response({"ok": True})
