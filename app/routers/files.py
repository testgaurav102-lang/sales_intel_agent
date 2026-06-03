import os
import uuid
from typing import Optional

from fastapi import APIRouter, HTTPException, Query, UploadFile, File, Form, Header, Depends

from app.config import settings
from app.models.file import (
    FileUploadResponse,
    FileUrlResponse,
    FileDeleteResponse,
    FileErrorResponse,
)
from app.services.data_loader import data_loader
from app.services.file_storage import file_storage

router = APIRouter()

SUPPORTED_EXTENSIONS = {"csv", "xls", "xlsx"}

MIME_TO_EXT = {
    "text/csv": "csv",
    "application/csv": "csv",
    "application/vnd.ms-excel": "xls",
    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet": "xlsx",
}


def verify_auth(authorization: Optional[str] = Header(None)):
    if not authorization:
        raise HTTPException(status_code=401, detail="Missing authorization header")
    return authorization


@router.post("/files", response_model=FileUploadResponse)
async def upload_file(
    file: UploadFile = File(...),
    fileName: Optional[str] = Form(None),
    mimeType: Optional[str] = Form(None),
    extension: Optional[str] = Form(None),
    authorization: str = Depends(verify_auth),
):
    content = await file.read()

    if not content or len(content) == 0:
        raise HTTPException(
            status_code=400,
            detail=FileErrorResponse(
                error_code="EMPTY_FILE",
                error_message="Empty File is Not Allowed",
            ).model_dump(),
        )

    ext = ""
    if extension:
        ext = extension.lower()
    elif file.filename and "." in file.filename:
        ext = file.filename.rsplit(".", 1)[-1].lower()
    elif mimeType:
        ext = MIME_TO_EXT.get(mimeType.lower(), "")
    elif file.content_type:
        ext = MIME_TO_EXT.get(file.content_type.lower(), "")

    mime = mimeType or file.content_type or "application/octet-stream"
    name = fileName or file.filename or f"file.{ext or 'csv'}"

    if not ext or ext not in SUPPORTED_EXTENSIONS:
        raise HTTPException(
            status_code=415,
            detail=FileErrorResponse(
                error_code="UNSUPPORTED_FILE",
                error_message=f"Unsupported file type: '{ext or 'unknown'}'",
            ).model_dump(),
        )
    print(len(content))
    if len(content) > settings.max_file_size_mb * 1024 * 1024:
        raise HTTPException(
            status_code=413,
            detail=FileErrorResponse(
                error_code="FILE_SIZE_EXCEEDED",
                error_message="File size exceeds maximum allowed limit",
            ).model_dump(),
        )

    os.makedirs(settings.upload_dir, exist_ok=True)
    file_path = os.path.join(settings.upload_dir, f"{uuid.uuid4().hex}_{name}")

    try:
        with open(file_path, "wb") as f:
            f.write(content)

        record = file_storage.store(
            file_name=name,
            size_in_bytes=len(content),
            mime_type=mime,
            extension=ext,
            file_path=file_path,
        )

        try:
            data_loader.load_file(file_path, name)
        except Exception:
            pass

        return FileUploadResponse(
            fileId=record.file_id,
            fileName=record.file_name,
            sizeInBytes=record.size_in_bytes,
            label=record.label,
        )
    except Exception:
        if os.path.exists(file_path):
            os.remove(file_path)
        raise HTTPException(
            status_code=400,
            detail=FileErrorResponse(
                error_code="COULD_NOT_PROCESS",
                error_message="File could not be processed",
            ).model_dump(),
        )


@router.get("/files/{file_id}/url", response_model=FileUrlResponse)
async def get_file_url(
    file_id: str,
    authorization: str = Depends(verify_auth),
):
    result = file_storage.generate_url(file_id)
    print(result)
    if result is None:
        raise HTTPException(
            status_code=404,
            detail=FileErrorResponse(
                error_code="FILE_NOT_FOUND",
                error_message="File not found",
            ).model_dump(),
        )
    return FileUrlResponse(**result)


@router.delete("/files", response_model=FileDeleteResponse)
async def delete_files(
    fileIds: str = Query(..., description="Comma-separated file IDs"),
    authorization: str = Depends(verify_auth),
):
    ids = [fid.strip() for fid in fileIds.split(",") if fid.strip()]
    results = file_storage.delete_many(ids)

    deleted = [fid for fid, ok in results.items() if ok]
    not_found = [fid for fid, ok in results.items() if not ok]

    return FileDeleteResponse(
        status="success",
        deleted=deleted,
        not_found=not_found,
    )
