import os
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse

from app.config import BASE_DIR
from app.database import init_db
from app.routers import accounts_router, admin_router, auth_router, sync_router, transactions_router


@asynccontextmanager
async def lifespan(_: FastAPI):
    init_db()
    yield


app = FastAPI(
    title="AccountsFlow — Company Accounts & Bank Statement Hub",
    version="1.0.0",
    lifespan=lifespan,
)

cors_origins_env = os.getenv("CORS_ORIGINS", "*").strip()
allow_origins = [o.strip() for o in cors_origins_env.split(",") if o.strip()] if cors_origins_env != "*" else ["*"]

app.add_middleware(
    CORSMiddleware,
    allow_origins=allow_origins,
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(auth_router.router)
app.include_router(accounts_router.router)
app.include_router(transactions_router.router)
app.include_router(admin_router.router)
app.include_router(sync_router.router)


@app.get("/api/health")
def health_check():
    return {"ok": True, "runtime": "python"}


def _root_file(filename: str) -> Path:
    return BASE_DIR / filename


@app.get("/")
def serve_index():
    return FileResponse(_root_file("index.html"))


@app.get("/styles.css")
@app.get("/static/styles.css")
def serve_styles():
    return FileResponse(_root_file("styles.css"), media_type="text/css")


@app.get("/app.js")
@app.get("/static/app.js")
def serve_app_js():
    return FileResponse(_root_file("app.js"), media_type="application/javascript")


@app.get("/client_parser.js")
def serve_client_parser_js():
    return FileResponse(_root_file("client_parser.js"), media_type="application/javascript")


@app.get("/config.js")
def serve_config_js():
    return FileResponse(_root_file("config.js"), media_type="application/javascript")
