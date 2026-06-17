import json
import os
import uuid
import time
import subprocess
import tempfile
import re
from typing import Optional
import boto3
from botocore.exceptions import ClientError

from reportlab.platypus import (
    SimpleDocTemplate,
    Paragraph,
    Spacer
)
from reportlab.lib.styles import getSampleStyleSheet

from svglib.svglib import svg2rlg

from reportlab.platypus import (
    SimpleDocTemplate,
    Paragraph,
    Spacer,
    Image,
    PageBreak
)
from reportlab.lib.styles import getSampleStyleSheet


from app.config import settings
#from app.services.aws_service import s3_client, BUCKET

from pathlib import Path

INDEX_FILE = os.path.join(settings.upload_dir, ".file_index.json")


class FileRecord:
    def __init__(
        self,
        file_id: str,
        file_name: str,
        size_in_bytes: int,
        mime_type: str,
        extension: str,
        file_path: str,
        label: Optional[str] = None,
        uploaded_at: Optional[float] = None,
    ):
        self.file_id = file_id
        self.file_name = file_name
        self.size_in_bytes = size_in_bytes
        self.mime_type = mime_type
        self.extension = extension
        self.file_path = file_path
        self.label = label or extension
        self.uploaded_at = uploaded_at or time.time()

    def to_dict(self) -> dict:
        return {
            "file_id": self.file_id,
            "file_name": self.file_name,
            "size_in_bytes": self.size_in_bytes,
            "mime_type": self.mime_type,
            "extension": self.extension,
            "file_path": self.file_path,
            "label": self.label,
            "uploaded_at": self.uploaded_at,
        }

    @classmethod
    def from_dict(cls, data: dict) -> "FileRecord":
        return cls(
            file_id=data["file_id"],
            file_name=data["file_name"],
            size_in_bytes=data["size_in_bytes"],
            mime_type=data["mime_type"],
            extension=data["extension"],
            file_path=data["file_path"],
            label=data.get("label"),
            uploaded_at=data.get("uploaded_at"),
        )


class FileStorageService:
    def __init__(self):
        self._files: dict[str, FileRecord] = {}
        self._load_index()

    def _index_path(self) -> str:
        return INDEX_FILE

    def _load_index(self):
        path = self._index_path()
        if not os.path.exists(path):
            return
        try:
            with open(path) as f:
                data = json.load(f)
            for item in data:
                record = FileRecord.from_dict(item)
                if os.path.exists(record.file_path):
                    self._files[record.file_id] = record
        except Exception:
            self._files = {}

    def _save_index(self):
        os.makedirs(os.path.dirname(self._index_path()), exist_ok=True)
        data = [r.to_dict() for r in self._files.values()]
        with open(self._index_path(), "w") as f:
            json.dump(data, f, indent=2)

    def store(
        self,
        file_name: str,
        size_in_bytes: int,
        mime_type: str,
        extension: str,
        file_path: str,
        label: Optional[str] = None,
    ) -> FileRecord:
        file_id = str(uuid.uuid4())
        record = FileRecord(
            file_id=file_id,
            file_name=file_name,
            size_in_bytes=size_in_bytes,
            mime_type=mime_type,
            extension=extension,
            file_path=file_path,
            label=label,
        )
        self._files[file_id] = record
        self._save_index()
        return record

    def get(self, file_id: str) -> Optional[FileRecord]:
        return self._files.get(file_id)

    def delete(self, file_id: str) -> bool:
        record = self._files.pop(file_id, None)
        if record is None:
            return False
        try:
            if os.path.exists(record.file_path):
                os.remove(record.file_path)
        except OSError:
            pass
        self._save_index()
        return True

    def delete_many(self, file_ids: list[str]) -> dict:
        results = {}
        for fid in file_ids:
            results[fid] = self.delete(fid)
        return results

    def generate_url(self, file_id: str, expiry_seconds: int = 3600) -> Optional[dict]:
        record = self.get(file_id)
        if record is None:
            return None
        return {
            "url": f"{settings.base_url}/files/{file_id}/download",
            "expiresIn": expiry_seconds,
            "mimeType": record.mime_type,
            "fileName": record.file_name,
            "sizeInBytes": record.size_in_bytes,
        }


def render_mermaid_to_svg(mermaid_code: str):
    """
    Render Mermaid code to SVG using Mermaid CLI.
    Returns (svg_path, mmd_path)
    """

    with tempfile.NamedTemporaryFile(
        mode="w",
        suffix=".mmd",
        delete=False,
        encoding="utf-8"
    ) as f:
        f.write(mermaid_code.strip())
        mmd_file = f.name

    svg_file = mmd_file.replace(".mmd", ".svg")

    result = subprocess.run(
        [
            "mmdc",
            "-i", mmd_file,
            "-o", svg_file,
            "-b", "white"
        ],
        capture_output=True,
        text=True
    )

    if result.returncode != 0:
        raise RuntimeError(
            f"Mermaid rendering failed:\n{result.stderr}"
        )

    return svg_file, mmd_file


def create_pdf_from_llm_response(
    content: str,
    output_pdf: str
):
    doc = SimpleDocTemplate(output_pdf)

    styles = getSampleStyleSheet()

    elements = []

    parts = re.split(
        r"```mermaid\s*(.*?)```",
        content,
        flags=re.DOTALL
    )

    for idx, part in enumerate(parts):

        # Normal text block
        if idx % 2 == 0:

            text = part.strip()

            if text:

                for line in text.split("\n"):

                    if line.strip():

                        elements.append(
                            Paragraph(
                                line.replace("&", "&amp;"),
                                styles["BodyText"]
                            )
                        )

                elements.append(
                    Spacer(1, 10)
                )

        # Mermaid block
        else:

            svg_file = None
            mmd_file = None

            try:

                svg_file, mmd_file = render_mermaid_to_svg(part)

                drawing = svg2rlg(svg_file)

                elements.append(drawing)

                elements.append(
                    Spacer(1, 15)
                )

            except Exception as e:

                elements.append(
                    Paragraph(
                        f"<b>Failed to render Mermaid diagram:</b><br/>{str(e)}",
                        styles["BodyText"]
                    )
                )

                elements.append(
                    Spacer(1, 10)
                )

            finally:

                for file_path in [svg_file, mmd_file]:

                    if (
                        file_path
                        and os.path.exists(file_path)
                    ):
                        try:
                            os.remove(file_path)
                        except Exception:
                            pass

    doc.build(elements)

    
def get_llm_response_report(file_id: str):
    prefix = f"{file_id}/original/"

    response = s3_client.list_objects_v2(
        Bucket=BUCKET,
        Prefix=prefix
    )
    print('chk 5')
    objects = response.get("Contents", [])

    if not objects:
        return None

    # There will always be only one original file
    s3_key = objects[0]["Key"]
    file_name = s3_key.split("/")[-1]
    print('chk 6')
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
            return None

        if code in ["404", "NoSuchKey"]:
            return None
        print('\n\n Error',str(e))
        return None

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

        return signed_url

    except Exception as e:
        print(str(e))
        return None


file_storage = FileStorageService()
