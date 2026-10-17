"""Preview-local helpers; never write legacy audit or data directories."""
import os
import uuid
from pathlib import Path

def atomic_write(path, data):
    path=Path(path)
    path.parent.mkdir(parents=True,exist_ok=True)
    tmp=path.with_name(path.name+'.'+uuid.uuid4().hex+'.tmp')
    try:
        tmp.write_bytes(data)
        os.replace(tmp,path)
    finally:
        tmp.unlink(missing_ok=True)

def write_audit(client, action, allowed, detail=None):
    # Transport authentication and minimal usage events live in the profile store.
    # No legacy audit import: its default root belongs to the running V4 service.
    pass
