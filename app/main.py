from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles

from app.routers import datev, demo, invoices, sap
from app.worker_pool import get_executor, shutdown_executor


@asynccontextmanager
async def lifespan(app: FastAPI):
    get_executor()  # start the worker pool eagerly, not on first request
    yield
    shutdown_executor()  # let in-flight invoices finish before the process exits


app = FastAPI(title="Invoice Automation Agent for SAP and DATEV", lifespan=lifespan)

# The demo frontend (Next.js dev server) runs on a different port - needs CORS
# to call this API and to keep an SSE connection open across origins.
app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:3000", "http://localhost:3100"],
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(sap.router)
app.include_router(datev.router)
app.include_router(invoices.router)
app.include_router(demo.router)

DEMO_INVOICES_DIR = Path(__file__).resolve().parent.parent / "data" / "demo" / "invoices"
DEMO_INVOICES_DIR.mkdir(parents=True, exist_ok=True)
app.mount("/demo-files", StaticFiles(directory=str(DEMO_INVOICES_DIR)), name="demo-files")


@app.get("/health")
def health() -> dict:
    return {"status": "ok"}
