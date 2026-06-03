import json
import os
import uuid
import time
from typing import Optional

from app.config import settings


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


file_storage = FileStorageService()
