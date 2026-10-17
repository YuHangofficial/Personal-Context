"""Install without git operations, user profile imports, or account credentials."""
from pathlib import Path
import argparse
import os
import subprocess
import sys
import time
import venv

from pac.runtime import default_data_dir

ROOT = Path(__file__).resolve().parent


def main():
    if sys.version_info < (3, 11):
        raise SystemExit('Python 3.11 or newer is required.')
    parser = argparse.ArgumentParser()
    parser.add_argument('--data-dir', default=str(default_data_dir()))
    args = parser.parse_args()
    from pac.store import Store
    store = Store(args.data_dir)
    started = time.monotonic()
    with store.db() as db:
        store._stat(db, 'installation_started', {})
    runtime = ROOT / '.venv' / ('Scripts/python.exe' if os.name == 'nt' else 'bin/python')
    try:
        if not runtime.exists():
            venv.EnvBuilder(with_pip=True).create(ROOT / '.venv')
        lock = ROOT / 'requirements-lock.txt'
        subprocess.run([str(runtime), '-m', 'pip', 'install', '-r', str(lock if lock.exists() else ROOT/'requirements.txt')], check=True)
        subprocess.run([str(runtime), str(ROOT/'main.py'), '--data-dir', str(Path(args.data_dir).resolve()), 'doctor'], check=True)
    except Exception as exc:
        with store.db() as db:
            store._stat(db, 'installation_failed', {'error_type': type(exc).__name__})
        raise
    with store.db() as db:
        store._stat(db, 'installation_completed', {'elapsed_seconds': round(time.monotonic()-started)})
    print('Dependencies ready; only local installation statistics recorded. No AI configuration changed. Run Start.cmd.')


if __name__ == '__main__':
    main()
