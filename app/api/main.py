"""FastAPI application entry point for CI-Medic webhook server."""
from fastapi import FastAPI

from app.api.routes import router
from app.core.logging import setup_logging

setup_logging()

app = FastAPI(
    title="CI-Medic",
    description="Webhook server for autonomous CI failure triage and verification.",
    version="0.1.0",
)

app.include_router(router)
