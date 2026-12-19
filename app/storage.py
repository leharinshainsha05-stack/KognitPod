"""File storage. Two backends with the same 4 methods (save/read/delete/delete_tree): LocalStorage (files on disk) and
DbStorage (bytes in the database, for hosts without a persistent disk). Pick with KP_STORAGE=local|db."""
import shutil
from pathlib import Path

from sqlalchemy import delete as sa_delete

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


class DbStorage:
    """Keeps file bytes in the `blobs` table. Survives restarts and redeploys because the database does."""

    def save(self, rel: str, data: bytes) -> str:
        from .db import SessionLocal
        from .models import Blob

        with SessionLocal() as db:
            row = db.get(Blob, rel)
            if row:
                row.data = data
            else:
                db.add(Blob(path=rel, data=data))
            db.commit()
        return rel

    def read(self, rel: str) -> bytes:
        from .db import SessionLocal
        from .models import Blob

        with SessionLocal() as db:
            row = db.get(Blob, rel)
            if row is None:
                raise FileNotFoundError(rel)
            return bytes(row.data)

    def delete(self, rel: str | None) -> None:
        if not rel:
            return
        from .db import SessionLocal
        from .models import Blob

        with SessionLocal() as db:
            db.execute(sa_delete(Blob).where(Blob.path == rel))
            db.commit()

    def delete_tree(self, rel_dir: str) -> None:
        from .db import SessionLocal
        from .models import Blob

        with SessionLocal() as db:
            db.execute(sa_delete(Blob).where(Blob.path.startswith(rel_dir.rstrip("/") + "/", autoescape=True)))
            db.commit()


_storage = None


def get_storage():
    global _storage
    if _storage is None:
        cfg = get_settings()
        _storage = DbStorage() if cfg.storage == "db" else LocalStorage(str(Path(cfg.data_dir) / "files"))
    return _storage
