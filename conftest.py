"""Point every test at synthetic, throwaway data.

`pac.connections` reads and writes the AI client configuration files under the
user's home directory, and `pac.runtime` resolves a default data directory under
LOCALAPPDATA. Tests must never see the real ones, so this module redirects HOME,
USERPROFILE, CODEX_HOME, LOCALAPPDATA and PAC_DATA_DIR to a scratch tree *before*
any test module imports the package.

This runs at import time (not in a fixture) because `pytest` imports `conftest.py`
before the test modules, and some tests compute paths at import.
"""
from __future__ import annotations

import os
import shutil
import tempfile
from pathlib import Path

_SCRATCH = Path(tempfile.mkdtemp(prefix='pac-tests-'))
_FAKE_HOME = _SCRATCH / 'home'
(_FAKE_HOME / '.codex').mkdir(parents=True, exist_ok=True)
(_SCRATCH / 'localappdata').mkdir(parents=True, exist_ok=True)

# Playwright keeps its browser binaries in LOCALAPPDATA, which we are about to
# redirect. That cache is a shared read-only download, not personal data, so point
# it back at the real one; otherwise every E2E test fails to launch a browser.
_REAL_LOCALAPPDATA = os.environ.get('LOCALAPPDATA')
if _REAL_LOCALAPPDATA:
    os.environ.setdefault('PLAYWRIGHT_BROWSERS_PATH',
                          str(Path(_REAL_LOCALAPPDATA) / 'ms-playwright'))

# Keep the real profile path reachable after the redirect. A test that claims "the
# user's own config was not touched" has to look at the actual file; reading
# USERPROFILE after this point would silently check the empty scratch directory
# instead and pass without proving anything.
_REAL_USERPROFILE = os.environ.get('USERPROFILE')
if _REAL_USERPROFILE:
    os.environ['PAC_TEST_REAL_USERPROFILE'] = _REAL_USERPROFILE
    os.environ['PAC_TEST_REAL_CLAUDE_JSON'] = str(
        Path(_REAL_USERPROFILE) / '.claude.json')

for _name, _value in (
    ('HOME', _FAKE_HOME),
    ('USERPROFILE', _FAKE_HOME),
    ('CODEX_HOME', _FAKE_HOME / '.codex'),
    ('LOCALAPPDATA', _SCRATCH / 'localappdata'),
    ('PAC_DATA_DIR', _SCRATCH / 'pac-data'),
):
    os.environ[_name] = str(_value)
os.environ.pop('APPDATA', None)


def pytest_sessionfinish(session, exitstatus):
    shutil.rmtree(_SCRATCH, ignore_errors=True)
