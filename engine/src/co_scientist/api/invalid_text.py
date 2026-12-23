from __future__ import annotations

from fastapi import FastAPI, Request
from fastapi.exception_handlers import request_validation_exception_handler
from fastapi.exceptions import RequestValidationError
from starlette.responses import JSONResponse, Response

_DETAIL = "The text contains a broken character. Remove it and try again."


def _invalid_text_response() -> JSONResponse:
    return JSONResponse({"detail": _DETAIL}, status_code=422)


async def _unicode_error_handler(request: Request, exc: Exception) -> Response:
    # Other codecs fail for reasons that are not the caller's text.
    if not isinstance(exc, UnicodeEncodeError) or exc.reason != "surrogates not allowed":
        raise exc
    return _invalid_text_response()


async def _validation_error_handler(request: Request, exc: Exception) -> Response:
    assert isinstance(exc, RequestValidationError)
    try:
        return await request_validation_exception_handler(request, exc)
    except UnicodeEncodeError:
        # The standard answer repeats the rejected input, which cannot be sent.
        return _invalid_text_response()


def install_invalid_text_handlers(app: FastAPI) -> None:
    """JSON can carry half of a surrogate pair, such as an emoji cut in two.
    Neither SQLite nor a response can encode it, so refuse it as bad input.
    """
    app.add_exception_handler(UnicodeEncodeError, _unicode_error_handler)
    app.add_exception_handler(RequestValidationError, _validation_error_handler)
