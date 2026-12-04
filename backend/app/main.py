"""Entry point that Uvicorn imports (app.main:app) + endpoint (GET /healthz)"""

from fastapi import Depends, FastAPI
from fastapi.responses import JSONResponse
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.db import get_db

app = FastAPI(title="Flip 7 Counter", version="0.1.0")

@app.get("/healthz")
async def healthz(db: AsyncSession = Depends(get_db)) -> JSONResponse:
    """Verify the FastAPI app and PostgreSQL database are reachable.

    :param db: Async database session injected by FastAPI.
    :returns: ``200`` JSON payload when healthy, or ``503`` if the database check fails.
    """
    try:
        # run a trivial query to confirm Postgres is accepting connections
        await db.execute(text("SELECT 1"))
        return JSONResponse(status_code=200, content={"status": "ok", "db": "ok"})
    except Exception:
        return JSONResponse(status_code=503, content={"status": "error", "db": "unreachable"})