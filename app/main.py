from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from app.config import STATIC_DIR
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

app.include_router(auth_router.router)
app.include_router(accounts_router.router)
app.include_router(transactions_router.router)
app.include_router(admin_router.router)
app.include_router(sync_router.router)

app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")


@app.get("/api/health")
def health_check():
    return {"ok": True}


@app.get("/")
def serve_index():
    return FileResponse(STATIC_DIR / "index.html")
