"""Lets open Forge windows know that another one changed something, so nobody has to refresh by hand.

Every successful write request bumps a counter. Windows ask for the counter and pass their own id, so a window is not
told about its own changes. It is kept in memory: after a restart `boot` differs and windows simply start again.
"""
from __future__ import annotations

import re
import uuid
from collections import deque
from typing import Any

from fastapi import APIRouter, FastAPI, Request

# requests that are sent as POST but change nothing another window shows
READ_ONLY = re.compile(r"/api/assisted/preview|/api/cast/|-preview$|/slice-plan$|/variant-costs$|/find$|/probe$|/pick-file$"
                       r"|/locate$|/scripting/(check|sql|zone)$")


class Changes:
    def __init__(self) -> None:
        self.boot = uuid.uuid4().hex
        self.rev = 0
        self.recent: deque[tuple[int, str]] = deque(maxlen=200)          # (rev, window that made it)

    def bump(self, window: str) -> None:
        self.rev += 1
        self.recent.append((self.rev, window))

    def since(self, rev: int, window: str) -> bool:
        """Has any window other than this one changed something after `rev`?"""
        if rev >= self.rev:
            return False
        if not self.recent or rev < self.recent[0][0] - 1:               # too far behind to tell
            return True
        return any(r > rev and w != window for r, w in self.recent)


def install(app: FastAPI) -> None:
    changes = app.state.changes = Changes()
    router = APIRouter()

    @router.get("/api/changes")
    def poll(since: int = 0, window: str = "") -> dict[str, Any]:
        return {"boot": changes.boot, "rev": changes.rev, "changed": changes.since(since, window)}

    @app.middleware("http")
    async def count(request: Request, call_next):
        response = await call_next(request)
        path = request.url.path
        if (request.method not in ("GET", "HEAD", "OPTIONS") and path.startswith("/api/")
                and response.status_code < 400 and not READ_ONLY.search(path)):
            changes.bump(request.headers.get("x-forge-window", ""))
        return response

    app.include_router(router)
