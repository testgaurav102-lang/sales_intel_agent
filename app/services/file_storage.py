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

from reportlab.lib import utils
from reportlab.platypus import (
    SimpleDocTemplate,
    Paragraph,
    Spacer,
    Image,
    PageBreak
)
from reportlab.lib.styles import getSampleStyleSheet
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib import colors
from reportlab.lib.enums import TA_CENTER

from app.config import settings
from app.services.aws_service import s3_client, BUCKET

from pathlib import Path

styles = getSampleStyleSheet()

cover_style = ParagraphStyle(
    "CoverTitle",
    parent=styles["Title"],
    alignment=TA_CENTER,
    fontSize=28,
    leading=34
)

heading1_style = ParagraphStyle(
    "Heading1Custom",
    parent=styles["Heading1"],
    spaceBefore=12,
    spaceAfter=8
)

heading2_style = ParagraphStyle(
    "Heading2Custom",
    parent=styles["Heading2"],
    spaceBefore=10,
    spaceAfter=6
)

heading3_style = ParagraphStyle(
    "Heading3Custom",
    parent=styles["Heading3"],
    spaceBefore=8,
    spaceAfter=4
)

body_style = ParagraphStyle(
    "BodyCustom",
    parent=styles["BodyText"],
    leftIndent=0,
    rightIndent=0,
    firstLineIndent=0,
    spaceAfter=4
)

bullet_style = ParagraphStyle(
    "BulletCustom",
    parent=body_style,
    leftIndent=20,
    bulletIndent=10
)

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


def render_mermaid_to_png(mermaid_code: str):
    """
    Render Mermaid diagram to PNG using Mermaid CLI.
    Returns:
        (png_file, mmd_file)
    """

    with tempfile.NamedTemporaryFile(
        mode="w",
        suffix=".mmd",
        delete=False,
        encoding="utf-8"
    ) as f:

        f.write(mermaid_code.strip())

        mmd_file = f.name

    png_file = mmd_file.replace(".mmd", ".png")

    BASE_DIR = Path(__file__).resolve().parent

    PUPPETEER_CONFIG = str(
        BASE_DIR / "puppeteer-config.json"
    )
    
    result = subprocess.run(
        [
            "mmdc",
            "-p", PUPPETEER_CONFIG,
            "-i", mmd_file,
            "-o", png_file,
            "-b", "white"
        ],
        capture_output=True,
        text=True
    )

    if result.returncode != 0:

        raise RuntimeError(
            f"Mermaid rendering failed:\n{result.stderr}"
        )

    if not os.path.exists(png_file):

        raise RuntimeError(
            "PNG file was not generated."
        )

    return png_file, mmd_file


def fit_image(path, max_width, max_height=450):
    """
    Scale image to fit within PDF page while preserving aspect ratio.
    """

    img = utils.ImageReader(path)
    orig_width, orig_height = img.getSize()

    width_ratio = max_width / orig_width
    height_ratio = max_height / orig_height

    ratio = min(width_ratio, height_ratio, 1.0)

    new_width = orig_width * ratio
    new_height = orig_height * ratio

    return Image(
        path,
        width=new_width,
        height=new_height
    )


def markdown_to_reportlab(text: str) -> str:
    text = text.replace("&", "&amp;")

    # **bold**
    text = re.sub(
        r"\*\*(.*?)\*\*",
        r"<b>\1</b>",
        text
    )

    return text

    
def get_llm_response_report(file_id: str):
    prefix = f"{file_id}/original/"

    response = s3_client.list_objects_v2(
        Bucket=BUCKET,
        Prefix=prefix
    )

    objects = response.get("Contents", [])

    if not objects:
        return None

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


def create_pdf_report(content: str):
    try:        
        file_id = str(uuid.uuid4())
        base_dir = Path("/tmp") / file_id
        original_dir = base_dir / "original"
        os.makedirs(original_dir, exist_ok=True)
        filename = 'Analysis Report.pdf'
        s3_key = f"{file_id}/original/{filename}"
        
        original_file_path = original_dir / filename
        doc = SimpleDocTemplate(
            str(original_file_path),
            leftMargin=40,
            rightMargin=40,
            topMargin=40,
            bottomMargin=40
        )

        is_first_analysis_section = True

        elements = []

        #
        # Extract report title (# Heading)
        #
        title_match = re.search(
            r"^\s*#\s+(.*?)\s*$",
            content,
            flags=re.MULTILINE
        )

        report_title = (
            title_match.group(1).strip()
            if title_match
            else "Analysis Report"
        )

        #
        # Remove title from content
        #
        content = re.sub(
            r"^\s*#\s+.*?$",
            "",
            content,
            count=1,
            flags=re.MULTILINE
        )

        #
        # Remove suggestions block
        #
        content = re.sub(
            r"```suggestions\s*.*?```",
            "",
            content,
            flags=re.DOTALL | re.IGNORECASE
        )

        #
        # Cover page
        #
        elements.append(
            Spacer(
                1,
                doc.height / 2 - 40
            )
        )

        elements.append(
            Paragraph(
                report_title,
                cover_style
            )
        )

        elements.append(PageBreak())

        #
        # Split content by Mermaid blocks
        #
        parts = re.split(
            r"```mermaid\s*(.*?)```",
            content,
            flags=re.DOTALL | re.IGNORECASE
        )

        for idx, part in enumerate(parts):

            #
            # TEXT BLOCK
            #
            if idx % 2 == 0:

                text = part.strip()

                if text:

                    for line in text.split("\n"):

                        line = line.strip()

                        if not line:
                            continue

                        line = markdown_to_reportlab(line)

                        #
                        # H1 already rendered on cover page
                        #
                        if line.startswith("# "):
                            continue

                        #
                        # H2 Analysis Section
                        #
                        elif line.startswith("## "):

                            if not is_first_analysis_section:
                                elements.append(PageBreak())

                            is_first_analysis_section = False

                            elements.append(
                                Paragraph(
                                    line[3:],
                                    heading2_style
                                )
                            )

                            elements.append(
                                Spacer(1, 10)
                            )

                        #
                        # H3
                        #
                        elif line.startswith("### "):

                            elements.append(
                                Paragraph(
                                    line[4:],
                                    heading3_style
                                )
                            )

                        #
                        # Bullet
                        #
                        elif line.startswith("- "):

                            elements.append(
                                Paragraph(
                                    line[2:],
                                    bullet_style,
                                    bulletText="•"
                                )
                            )

                        #
                        # Normal text
                        #
                        else:

                            elements.append(
                                Paragraph(
                                    line,
                                    body_style
                                )
                            )

                    elements.append(
                        Spacer(1, 10)
                    )

            #
            # MERMAID BLOCK
            #
            else:

                png_file = None
                mmd_file = None

                try:

                    png_file, mmd_file = render_mermaid_to_png(part)

                    img = fit_image(
                        png_file,
                        max_width=doc.width - 20,
                        max_height=350
                    )

                    img.hAlign = "CENTER"

                    elements.append(img)

                    elements.append(
                        Spacer(1, 15)
                    )

                except Exception as e:

                    print(
                        "Mermaid render error:",
                        str(e)
                    )

                    elements.append(
                        Paragraph(
                            f"<b>Failed to render Mermaid diagram:</b><br/>{str(e)}",
                            body_style
                        )
                    )

                    elements.append(
                        Spacer(1, 10)
                    )

                finally:

                    for file_path in [png_file, mmd_file]:

                        if (
                            file_path
                            and os.path.exists(file_path)
                        ):
                            try:
                                # Uncomment after testing
                                #os.remove(file_path)
                                pass

                            except Exception:
                                pass

        doc.build(elements)
        s3_client.upload_file(
            str(original_file_path),
            BUCKET,
            s3_key
        )
        pdf_path = get_llm_response_report(file_id)                   
        #print(f"\n\n\n PDF generated: {pdf_path}")
        if pdf_path:
            return {
                    "fileId": file_id,
                    "fileName": 'Analysis Report.pdf',
                    "sizeInBytes": os.path.getsize(str(original_file_path)),
                }
    except Exception as e:
        print('Error at report gen: ',str(e))
        if os.path.exists(original_file_path):
            os.remove(original_file_path)

file_storage = FileStorageService()
