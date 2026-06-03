from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.config import settings
from app.routers import metadata as metadata_router
from app.routers import chat as chat_router
from app.routers import files as files_router


@asynccontextmanager
async def lifespan(app: FastAPI):
    yield


app = FastAPI(
    title=settings.app_name,
    version="1.0.0",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(metadata_router.router, tags=["Metadata"])
app.include_router(chat_router.router, tags=["Chat"])
app.include_router(files_router.router, tags=["Files"])


@app.get("/health")
async def health():
    return {"status": "ok", "app": settings.app_name}

@app.get("/")
def root():
    return {
        "status": "healthy",
        "message": "Application is running"
    }
