"""Real build identification for the management UI - nothing is hardcoded.

Distinguishes three separate version axes, because they change for different
reasons:
  - product stage: a release-process label ('Functional Alpha');
  - software build: the Git commit the tree is at;
  - database schema versions: memory/bus/decision, owned by their migrators.
"""
from __future__ import annotations

import hashlib
import subprocess
from pathlib import Path

#: Product stage label, shown to the user. Changed by release process only.
PRODUCT_NAME = 'Personal Context'
STAGE = 'Functional Alpha'

_REPO_ROOT = Path(__file__).resolve().parents[1]


def commit_id() -> str:
    """Short commit id of the running tree, or 'unknown' when not available.

    Prefers `git rev-parse` on the actual checkout; falls back to parsing
    .git/HEAD directly so the UI still works in a packed or copied tree.
    """
    try:
        result = subprocess.run(
            ['git', '-C', str(_REPO_ROOT), 'rev-parse', '--short', 'HEAD'],
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            timeout=10, check=True, creationflags=subprocess.CREATE_NO_WINDOW
            if hasattr(subprocess, 'CREATE_NO_WINDOW') else 0)
        value = result.stdout.decode('utf-8', errors='replace').strip()
        if value:
            return value
    except Exception:
        pass
    try:
        head = (_REPO_ROOT / '.git' / 'HEAD').read_text(encoding='utf-8').strip()
        if head.startswith('ref: '):
            ref = (_REPO_ROOT / '.git' / head[5:]).read_text(encoding='utf-8').strip()
            return ref[:12]
        return head[:12]
    except Exception:
        return 'unknown'


def frontend_fingerprint() -> str:
    """Short digest of the shipped frontend assets; changes whenever they do."""
    digest = hashlib.sha256()
    for name in ('index.html', 'app.js', 'style.css'):
        digest.update((Path(__file__).parent / 'static' / name).read_bytes())
    return digest.hexdigest()[:12]


def schema_versions(store) -> dict:
    """The three database schema versions, read from the live stores."""
    from .store import LATEST_SCHEMA
    versions = {'memory': LATEST_SCHEMA, 'bus': None, 'decision': None}
    try:
        with store.bus.db() as db:
            row = db.execute('SELECT max(version) FROM schema_version').fetchone()
            versions['bus'] = row[0] if row else None
    except Exception:
        pass
    try:
        with store.db() as db:
            row = db.execute('SELECT max(version) FROM decision_schema').fetchone()
            versions['decision'] = row[0] if row else None
    except Exception:
        pass
    return versions


def build_info(store, test_mode: bool, data_dir_kind: str) -> dict:
    return {
        'product': PRODUCT_NAME,
        'stage': STAGE,
        'commit': commit_id(),
        'frontend': frontend_fingerprint(),
        'schema': schema_versions(store),
        'test_mode': bool(test_mode),
        'data_dir_kind': data_dir_kind,
    }
