"""Request bodies and uploads read up to a limit, so one caller cannot fill this PC's memory.

    from src.safe_files.safe_body import limited_body, limited_json, limited_upload

    body = await limited_body(request, MAX_BODY_BYTES)      # instead of await request.body()
    data = await limited_json(request, MAX_BODY_BYTES)      # instead of await request.json()
    photo = await limited_upload(file, MAX_UPLOAD_BYTES)    # instead of await file.read()

Above the limit each raises Starlette's `HTTPException` with status 413, which a FastAPI or Starlette app
answers by itself. A declared length above the limit is refused before a byte is read; the bytes are counted
as well, because a caller may declare no length or a wrong one. The limit has no default: what fits a
settings form does not fit a photo.

A body read this way stays on the request, as after `request.body()`: a later `body()`, `json()` or limited
read gets the same bytes, and a later limited read keeps to its own limit.

`limited_json` raises `ValueError` for a body that is not JSON, as `request.json()` does. Catch `ValueError`
around it, not `Exception`, which would also swallow the 413.

`limited_upload` bounds what is held in memory. The framework has already written the whole upload to a
temporary file when a route with an `UploadFile` parameter starts, so the disk is not bounded by it.

Reference: docs/ratchets/safety/security-ratchet.md ("Limited bodies"). Vendor-verbatim (manifest key
`safe_body`). Needs Starlette, which every FastAPI app has; imported only when a body is refused. Python 3.9+.
"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any, NoReturn

if TYPE_CHECKING:
    from starlette.datastructures import UploadFile
    from starlette.requests import Request

CHUNK_BYTES = 65_536


def _refuse(what: str) -> NoReturn:
    from starlette.exceptions import HTTPException

    raise HTTPException(status_code=413, detail=f"the {what} is too large")


async def limited_body(request: Request, max_bytes: int) -> bytes:
    """The whole request body, or a 413 when it is longer than `max_bytes`."""
    declared = request.headers.get("content-length", "")
    if declared.isdecimal() and int(declared) > max_bytes:
        _refuse("request body")
    body = bytearray()
    async for chunk in request.stream():
        if len(body) + len(chunk) > max_bytes:
            _refuse("request body")
        body += chunk
    # Where Starlette's `body()`, `json()` and `stream()` look, so the request can be read again.
    request._body = bytes(body)
    return request._body


async def limited_json(request: Request, max_bytes: int) -> Any:
    """The request body parsed as JSON; a 413 above `max_bytes`, `ValueError` when it is not JSON."""
    return json.loads(await limited_body(request, max_bytes))


async def limited_upload(file: UploadFile, max_bytes: int) -> bytes:
    """The rest of an uploaded file, or a 413 when it is longer than `max_bytes`."""
    if file.size is not None and file.size > max_bytes:
        _refuse("uploaded file")
    data = bytearray()
    while chunk := await file.read(min(CHUNK_BYTES, max_bytes + 1 - len(data))):
        data += chunk
        if len(data) > max_bytes:
            _refuse("uploaded file")
    return bytes(data)
