"""Local file storage. Swap this class for S3/Supabase Storage later; the rest of the app only uses these 4 methods."""
import shutil
from pathlib import Path

from .config import get_settings


class LocalStorage:
    def __init__(self, root: str):
        self.root = Path(root).resolve()
        self.root.mkdir(parents=True, exist_ok=True)

    def _path(self, rel: str) -> Path:
        p = (self.root / rel).resolve()
        if self.root != p and self.root not in p.parents:
            raise ValueError("path escapes storage root")
        return p

    def save(self, rel: str, data: bytes) -> str:
        p = self._path(rel)
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_suffix(p.suffix + ".tmp")
        tmp.write_bytes(data)
        tmp.replace(p)
        return rel

    def read(self, rel: str) -> bytes:
        return self._path(rel).read_bytes()

    def delete(self, rel: str | None) -> None:
        if not rel:
            return
        try:
            self._path(rel).unlink(missing_ok=True)
        except ValueError:
            pass

    def delete_tree(self, rel_dir: str) -> None:
        try:
            shutil.rmtree(self._path(rel_dir), ignore_errors=True)
        except ValueError:
            pass


_storage: LocalStorage | None = None


def get_storage() -> LocalStorage:
    global _storage
    if _storage is None:
        _storage = LocalStorage(str(Path(get_settings().data_dir) / "files"))
    return _storage
