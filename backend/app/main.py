"""Point d'entrée FastAPI de DataMind AI."""

from __future__ import annotations

import logging

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from app.api.routes import router
from app.config import get_settings

settings = get_settings()
logging.basicConfig(level=settings.log_level.upper(),
                    format="%(asctime)s %(levelname)s [%(name)s] %(message)s")

app = FastAPI(title="DataMind AI", version="0.1.0",
              description="Query your PostgreSQL database in natural language.")

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origin_list,  # CORS restreint aux origines autorisées
    allow_methods=["GET", "POST", "PUT", "DELETE"],
    allow_headers=["Content-Type"],
)
app.include_router(router)


@app.exception_handler(RequestValidationError)
async def validation_error_handler(_request: Request, _exc: RequestValidationError) -> JSONResponse:
    return JSONResponse(status_code=422, content={"detail": "Invalid request: please check the fields sent."})


@app.exception_handler(Exception)
async def unexpected_error_handler(_request: Request, exc: Exception) -> JSONResponse:
    logging.getLogger("datamind.api").exception("Erreur non gérée", exc_info=exc)
    return JSONResponse(status_code=500, content={"detail": "An unexpected error occurred."})
