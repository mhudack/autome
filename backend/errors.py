"""An HTTP error with a stable machine-readable `code` beside `detail`.

The convention main.py set for ClaudeNotConnected and ClaudeBusy: the body is
{"detail": <text for the person>, "code": <stable identifier>}. Clients branch
on `code`, never on the wording, so the copy can change without breaking the
iOS app or the web upload page.

Raise CodedHTTPException from a route; main.py registers coded_error_response
for it. It is still an HTTPException, so a caller (or a test) that catches
HTTPException sees status_code and detail as before.
"""

from typing import Optional

from fastapi import HTTPException
from fastapi.responses import JSONResponse


class CodedHTTPException(HTTPException):
    def __init__(self, status_code: int, code: str, detail: str,
                 headers: Optional[dict] = None):
        super().__init__(status_code=status_code, detail=detail, headers=headers)
        self.code = code


async def coded_error_response(request, exc: CodedHTTPException) -> JSONResponse:
    return JSONResponse(status_code=exc.status_code,
                        content={"detail": exc.detail, "code": exc.code},
                        headers=getattr(exc, "headers", None))
