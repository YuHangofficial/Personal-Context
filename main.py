"""Personal Context 0.2 Functional Alpha — local management server entry."""
from pathlib import Path
import argparse
import os
import secrets
import sys
import webbrowser

from pac.runtime import DATA_DIR_NAME, FORBIDDEN_DATA_DIRS, default_data_dir


def guard_data_dir(root):
    """Refuse to open another build's database by accident.

    Refuses data directories that belong to another published or legacy build
    (matched by name under LOCALAPPDATA), and any data directory placed inside
    this repository's own source tree.
    """
    base = Path(os.environ.get('LOCALAPPDATA') or Path.home() / '.local' / 'share')
    for name, description in FORBIDDEN_DATA_DIRS.items():
        forbidden = (base / name).resolve()
        if root == forbidden:
            raise SystemExit(
                f'拒绝启动：数据目录指向{description}（{forbidden}）。\n'
                f'本构建使用 {DATA_DIR_NAME}。'
                f'如需刻意打开，请设置 PAC_DATA_DIR 指向一个独立的目录。'
            )
    # A data directory inside this repository's source tree is a mistake too:
    # tests and packaged runs must never write into the shipped code.
    source_tree = Path(__file__).resolve().parent
    try:
        root.relative_to(source_tree)
    except ValueError:
        pass
    else:
        raise SystemExit(f'拒绝启动：数据目录位于本项目的源码目录内（{root}）。')


def main():
    parser = argparse.ArgumentParser(description='PersonalAIContext 0.2 Profile Bridge')
    parser.add_argument('--data-dir', default=str(default_data_dir()))
    sub = parser.add_subparsers(dest='command', required=True)
    manage = sub.add_parser('manage')
    manage.add_argument('--port', type=int, default=8798)
    manage.add_argument('--no-browser', action='store_true')
    manage.add_argument('--test-mode', action='store_true', help='Show an explicit synthetic-test banner')
    mcp = sub.add_parser('mcp')
    mcp.add_argument('--key-file', required=True)
    sub.add_parser('doctor')
    args = parser.parse_args()
    root = Path(args.data_dir).resolve()
    guard_data_dir(root)
    if args.command == 'mcp':
        from pac.mcp_server import server
        from pac.service import Service
        # Refuse to start on a dead credential. The MCP handshake never checks it,
        # so otherwise the client reports a healthy connection and then every tool
        # call fails - the user is told 'connected' and gets errors, which is the
        # kind of false success this product is built to avoid. Exiting non-zero
        # makes the client show the server as failed instead.
        try:
            credential = Path(args.key_file).read_text(encoding='utf-8').strip()
            Service(root).call(credential, 'context_get_capabilities')
        except Exception as exc:
            # The ASCII prefix is deliberate: a client capturing this pipe decodes
            # it with whatever the host locale is, and the Chinese sentence mangles
            # under cp936. The machine-readable part must survive that.
            print(f'personal-context: invalid-or-revoked-credential ({type(exc).__name__}) '
                  f'- 连接凭据无效、已撤销或无法读取，请在管理页重新连接这个 AI。',
                  file=sys.stderr)
            raise SystemExit(2)
        server(root, args.key_file).run(transport='stdio')
    elif args.command == 'doctor':
        import sqlite3
        import fastapi
        import mcp
        import tomlkit
        print('Python:', sys.version.split()[0], '| SQLite:', sqlite3.sqlite_version)
        print('Dependencies OK. Data directory:', root)
        print('Real client use of the profile and live provider connectivity are NOT covered by doctor.')
    else:
        import uvicorn
        import socket
        from pac.web import create_app
        from pac.connections import atomic_write
        # Bind before rotating the fallback key or opening a browser.
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            sock.bind(('127.0.0.1', args.port))
        except OSError:
            sock.close()
            print('管理页可能已经运行。请使用已打开的浏览器；如需重启，先关闭原来的启动窗口。')
            return
        root.mkdir(parents=True, exist_ok=True)
        secret = secrets.token_urlsafe(32)
        login = root / 'admin-login.key'
        atomic_write(login, secret)
        print('正在打开设置页面，无需选择文件。请保留这个窗口。')
        print('仅在自动登录失败时，使用这个备用登录文件（不要发给他人）：', login)
        url = f'http://127.0.0.1:{args.port}'
        ticket = secrets.token_urlsafe(32)
        app = create_app(root, secret, args.port, args.test_mode, launch_ticket=ticket)
        server = uvicorn.Server(uvicorn.Config(app, host='127.0.0.1', port=args.port, access_log=False))
        if not args.no_browser:
            import threading
            import time
            def open_when_ready():
                for _ in range(200):
                    if server.started:
                        webbrowser.open(url + '/#launch=' + ticket)
                        return
                    time.sleep(.1)
            threading.Thread(target=open_when_ready, daemon=True).start()
        import threading
        from pac.bus.worker import run as sync_run
        stopped=threading.Event()
        worker=threading.Thread(target=sync_run,args=(root/'bus',stopped),daemon=True)
        worker.start()
        try:
            server.run(sockets=[sock])
        finally:
            stopped.set()
            worker.join(timeout=2)
            sock.close()


if __name__ == '__main__':
    main()
