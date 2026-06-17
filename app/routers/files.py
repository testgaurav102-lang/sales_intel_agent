import os
import uuid
from typing import Optional

from pathlib import Path
from fastapi import Path as FPath
from fastapi import APIRouter, HTTPException, Query, UploadFile, File, Form, Header, Depends
from fastapi.responses import FileResponse

from app.config import settings
from app.models.file import (
    FileUploadResponse,
    FileUrlResponse,
    FileDeleteResponse,
    FileErrorResponse,
)
from app.services.data_loader import data_loader
from app.services.file_storage import file_storage
from app.services.aws_service import s3_client, BUCKET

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
    if len(content) > settings.max_file_size_mb * 1024 * 1024:
        raise HTTPException(
            status_code=413,
            detail=FileErrorResponse(
                error_code="FILE_SIZE_EXCEEDED",
                error_message="File size exceeds maximum allowed limit",
            ).model_dump(),
        )

    file_id = str(uuid.uuid4())
    # os.makedirs(settings.upload_dir, exist_ok=True)
    # file_path = os.path.join(settings.upload_dir, f"{file_id}_{name}")
    # with open(file_path, "wb") as f:
    #         f.write(content)

    # record = file_storage.store(
    #     file_id = file_id,
    #     file_name=name,
    #     size_in_bytes=len(content),
    #     mime_type=mime,
    #     extension=ext,
    #     file_path=file_path,
    # )
    try:
        

        # upload file to S3
        base_dir = Path("/tmp") / file_id
        original_dir = base_dir / "original"
        os.makedirs(original_dir, exist_ok=True)
        s3_key = f"{file_id}/original/{file.filename}"
        
        original_file_path = original_dir / file.filename

        with open(original_file_path, "wb") as f:
            f.write(content)
       
        # s3_client.upload_file(
        #     str(original_file_path),
        #     BUCKET,
        #     s3_key
        # )

        # response = s3_client.head_object(
        #     Bucket=BUCKET,
        #     Key=s3_key
        # )
        #print("S3 object exists:", response["ResponseMetadata"]["HTTPStatusCode"])
        #file_url = f"https://{BUCKET}.s3.ap-south-1.amazonaws.com/{s3_key}"
        #print("File URL:", file_url)

        try:
            data_loader.load_file(original_file_path, name)
        except Exception as e:
            print(f"Error loading file: {e}")
            pass

        return FileUploadResponse(
            fileId=file_id,
            fileName=name,
            sizeInBytes=len(content),
            label="Confidential",
        )
    except Exception as e:
        print(str(e))
        if os.path.exists(original_file_path):
            os.remove(original_file_path)
        raise HTTPException(
            status_code=400,
            detail=FileErrorResponse(
                error_code="COULD_NOT_PROCESS",
                error_message="File could not be processed",
            ).model_dump(),
        )


@router.get("/files/{file_id}/url")
async def download_file(file_id: str):
    try:
        # ---------------------------------------------------------
        # 1️⃣ FIND ORIGINAL FILE KEY IN S3
        # ---------------------------------------------------------
        prefix = f"{file_id}/original/"

        response = s3_client.list_objects_v2(
            Bucket=BUCKET,
            Prefix=prefix
        )

        objects = response.get("Contents", [])

        if not objects:
            return {
                "error_code": "FILE_NOT_FOUND",
                "error_message": "The specified file ID does not exist"
            }

        # There will always be only one original file
        s3_key = objects[0]["Key"]
        file_name = s3_key.split("/")[-1]

        # ---------------------------------------------------------
        # 2️⃣ FETCH FILE METADATA
        # ---------------------------------------------------------
        try:
            head = s3_client.head_object(
                Bucket=BUCKET,
                Key=s3_key
            )

        except ClientError as e:

            code = e.response["Error"]["Code"]

            if code in ["403", "AccessDenied"]:
                return {
                    "error_code": "ACCESS_DENIED",
                    "error_message": "No permission to access this file"
                }

            if code in ["404", "NoSuchKey"]:
                return {
                    "error_code": "FILE_NOT_FOUND",
                    "error_message": "The specified file ID does not exist"
                }

            return {
                "error_code": "INTERNAL_ERROR",
                "error_message": "Failed to fetch file metadata"
            }

        mime_type = head.get("ContentType", "application/octet-stream")
        size_in_bytes = head.get("ContentLength", 0)

        # ---------------------------------------------------------
        # 3️⃣ CREATE PRESIGNED URL
        # ---------------------------------------------------------
        expires_in = 3600

        try:

            signed_url = s3_client.generate_presigned_url(
                ClientMethod="get_object",
                Params={
                    "Bucket": BUCKET,
                    "Key": s3_key
                },
                ExpiresIn=expires_in
            )

        except Exception as e:

            msg = str(e).lower()

            if "expired" in msg or "timeout" in msg:
                return {
                    "error_code": "URL_EXPIRED",
                    "error_message": "File access URL has expired"
                }

            return {
                "error_code": "INTERNAL_ERROR",
                "error_message": "Failed to generate file URL",
            }

        # ---------------------------------------------------------
        # 4️⃣ RETURN FINAL RESPONSE
        # ---------------------------------------------------------
        return {
            "url": signed_url,
            "expiresIn": expires_in,
            "mimeType": mime_type,
            "fileName": file_name,
            "sizeInBytes": size_in_bytes,
        }

    except Exception as e:

        print(f"Unhandled error for fileId={fileId}: {e}")

        return {
            "error_code": "INTERNAL_ERROR",
            "error_message": str(e),
        }


@router.delete("/files")
async def delete_files(fileIds):
    try:
        file_ids = [fid.strip() for fid in fileIds.split(",") if fid.strip()]

        # ---------------------------------------------------------
        # 1️⃣ FIND ALL FILES FOR THIS FILE ID
        # ---------------------------------------------------------
        for fileId in file_ids:
            prefix = f"{fileId}/"

            # ---------------------------------------------------------
            # 1️⃣ LIST OBJECTS
            # ---------------------------------------------------------
            response = s3_client.list_objects_v2(
                Bucket=BUCKET,
                Prefix=prefix
            )

            contents = response.get("Contents")

            if not contents:
                continue

            # ---------------------------------------------------------
            # 2️⃣ PREPARE DELETE LIST
            # ---------------------------------------------------------
            objects_to_delete = []

            for obj in contents:

                key = obj["Key"]

                print("Deleting:", key)

                objects_to_delete.append({
                    "Key": key
                })

            # ---------------------------------------------------------
            # 3️⃣ DELETE OBJECTS
            # ---------------------------------------------------------
            delete_response = s3_client.delete_objects(
                Bucket=BUCKET,
                Delete={
                    "Objects": objects_to_delete,
                    "Quiet": False
                }
            )

            print("Delete response:", delete_response)

            deleted = delete_response.get("Deleted", [])

        return {
            "message": "File deleted successully"
        }

    except Exception as e:
        logger.error(f"Unhandled delete error for fileId={fileId}: {e}")
        return {
            "error_code": "DELETE_FAILED",
            "error_message": "Failed to delete files due to internal error"
        }

