import logging
import os
from fastapi import FastAPI, Request, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from sqlalchemy import text

from .db import Base, ENGINE, db_session
from .routes import projects, jobs, resolve

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger("tadnar")

app = FastAPI(title="tADnar Backend")

cors_origins = [o.strip() for o in os.getenv("CORS_ORIGINS", "*").split(",") if o.strip()]
allow_credentials = "*" not in cors_origins
app.add_middleware(
    CORSMiddleware,
    allow_origins=cors_origins,
    allow_credentials=allow_credentials,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.exception_handler(Exception)
async def unhandled_exception(request: Request, exc: Exception):
    if isinstance(exc, HTTPException):
        return JSONResponse(status_code=exc.status_code, content={"error": exc.detail})
    logger.exception("Unhandled error: %s", exc)
    return JSONResponse(status_code=500, content={"error": "Internal server error"})


@app.on_event("startup")
async def startup():
    Base.metadata.create_all(ENGINE)


@app.get("/healthz")
async def healthz():
    return {"ok": True}


@app.get("/healthz/db")
async def healthz_db():
    with db_session() as session:
        session.execute(text("SELECT 1"))
    return {"ok": True, "db": "up"}


app.include_router(resolve.router)
app.include_router(projects.router)
app.include_router(jobs.router)
