from __future__ import annotations

from fastapi import FastAPI

from app.api.routes import router as reconciliation_router


def create_app() -> FastAPI:
    app = FastAPI(title="Financial Reconciliation System", version="0.1.0")
    app.include_router(reconciliation_router)
    return app


app = create_app()

