"""Where this build keeps its data.

The published 0.2 preview stored live user data in
``%LOCALAPPDATA%\\PersonalAIContextPreview``. This development build must never
open that directory, so it uses its own name and honours ``PAC_DATA_DIR`` for
tests and throwaway runs.
"""
from __future__ import annotations

import os
from pathlib import Path

#: Directory name under LOCALAPPDATA. Deliberately different from every other
#: installation so no two builds can ever share a database.
DATA_DIR_NAME = 'PersonalAIContextPreview-V6'

#: Set this to point a run at a scratch directory (E2E tests, demos, migrations).
ENV_OVERRIDE = 'PAC_DATA_DIR'

#: Data directories this build must refuse to open, with the reason to show.
#: Each of these holds work or user data belonging to another build.
FORBIDDEN_DATA_DIRS = {
    'PersonalAIContextPreview': '已发布预览版的正式数据',
    'PersonalAIContextPreview-OvernightV2': 'V2 开发版的数据',
    'PersonalAIContextPreview-V3': 'V3 测试版的数据',
    'PersonalAIContextPreview-V4': 'V4 测试版的数据',
    'PersonalAIContextPreview-V5': 'V5 测试版的数据',
}


def default_data_dir() -> Path:
    override = os.environ.get(ENV_OVERRIDE)
    if override:
        return Path(override).expanduser()
    base = os.environ.get('LOCALAPPDATA') or str(Path.home() / '.local' / 'share')
    return Path(base) / DATA_DIR_NAME
