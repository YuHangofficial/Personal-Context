"""Local project configs: explicit preview, backup and guarded restore."""
import hashlib
import json
import os
from pathlib import Path
import sys
import uuid


def user_target(client, home=None):
    base = Path(home or Path.home()).resolve()
    if client == 'codex':
        return Path(os.environ.get('CODEX_HOME', str(base / '.codex'))) / 'config.toml' if home is None else base / '.codex' / 'config.toml'
    if client == 'claude-code':
        return base / '.claude.json'
    raise ValueError('未知客户端')


def configured_client_id(root, client, home=None):
    """Read only the configured key-file path; never load the key itself."""
    target = user_target(client, home)
    if not target.is_file():
        return None
    try:
        raw = target.read_text(encoding='utf-8')
        if client == 'codex':
            import tomlkit
            server = tomlkit.parse(raw).get('mcp_servers', {}).get('personal-context', {})
        else:
            server = json.loads(raw).get('mcpServers', {}).get('personal-context', {})
        args = list(server.get('args', []))
        key = Path(str(args[args.index('--key-file') + 1])).resolve()
        directory = (Path(root).resolve() / 'credentials').resolve()
        return key.stem if key.parent == directory and key.suffix == '.key' else None
    except Exception:  # Malformed or unrelated client config cannot block local startup.
        return None


def reconcile_user_clients(store, root, home=None):
    """Retire duplicate preview-era credentials, keeping the configured one."""
    rows = [r for r in store.clients() if r['project'] is None and not r['revoked']]
    for client in ('codex', 'claude-code'):
        matches = [r for r in rows if r['name'] == client]
        if len(matches) < 2:
            continue
        configured = configured_client_id(root, client, home)
        winner = next((r for r in matches if r['id'] == configured), None)
        winner = winner or max(matches, key=lambda r: (r['created_at'], r['id']))
        for row in matches:
            if row['id'] != winner['id']:
                store.revoke(row['id'])


def plan(root, client, project_path, client_id, user_level=False, home=None):
    project_path = Path(home or Path.home()).resolve() if user_level else Path(project_path).resolve()
    if not project_path.is_dir():
        raise ValueError('项目目录不存在')
    if client == 'codex':
        target = user_target(client, home) if user_level else project_path / '.codex' / 'config.toml'
    elif client == 'claude-code':
        target = user_target(client, home) if user_level else project_path / '.mcp.json'
    else:
        raise ValueError('未知客户端')
    key = Path(root).resolve() / 'credentials' / (client_id + '.key')
    args = [str(Path(__file__).resolve().parents[1] / 'main.py'), '--data-dir', str(Path(root).resolve()),
            'mcp', '--key-file', str(key)]
    existing = target.read_text(encoding='utf-8') if target.exists() else ''
    if client == 'claude-code':
        config = json.loads(existing) if existing else {}
        servers = config.setdefault('mcpServers', {})
        conflict = 'personal-context' in servers
        servers['personal-context'] = {'command': sys.executable, 'args': args}
        content = json.dumps(config, ensure_ascii=False, indent=2) + '\n'
    else:
        import tomlkit
        config = tomlkit.parse(existing)
        servers = config.setdefault('mcp_servers', tomlkit.table())
        conflict = 'personal-context' in servers
        servers['personal-context'] = {'command': sys.executable, 'args': args}
        content = tomlkit.dumps(config)
    return {'client': client, 'client_id': client_id, 'target': str(target),
            'content': content, 'replaces_personal_context': conflict,
            'before_sha256': hashlib.sha256(existing.encode()).hexdigest(),
            'warning': '用户级连接；项目内已有同名连接可能优先，请核对客户端实际读取结果。' if user_level else '旧项目级配置；请改用用户级连接。'}


def atomic_write(path, text):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + '.' + uuid.uuid4().hex + '.tmp')
    try:
        tmp.write_text(text, encoding='utf-8')
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def apply(root, preview):
    target = Path(preview['target'])
    old = target.read_text(encoding='utf-8') if target.exists() else ''
    if hashlib.sha256(old.encode()).hexdigest() != preview['before_sha256']:
        raise ValueError('配置已变化，请重新预览')
    folder = Path(root) / 'config-backups'
    folder.mkdir(parents=True, exist_ok=True)
    identifier = uuid.uuid4().hex
    record = {'target': str(target), 'existed': target.exists(), 'before': old,
              'after_sha256': hashlib.sha256(preview['content'].encode()).hexdigest()}
    atomic_write(folder / (identifier + '.json'), json.dumps(record, ensure_ascii=False))
    atomic_write(target, preview['content'])
    return {'backup_id': identifier, 'status': 'configured_not_verified', 'target': str(target)}


def restore(root, identifier):
    if len(identifier) != 32 or any(c not in '0123456789abcdef' for c in identifier):
        raise ValueError('备份编号无效')
    record = json.loads((Path(root) / 'config-backups' / (identifier + '.json')).read_text(encoding='utf-8'))
    target = Path(record['target'])
    current = target.read_text(encoding='utf-8') if target.exists() else ''
    if hashlib.sha256(current.encode()).hexdigest() != record['after_sha256']:
        raise ValueError('配置后来已修改，不能自动覆盖；请手动比较备份')
    if record['existed']:
        atomic_write(target, record['before'])
    else:
        target.unlink()
    return {'status': 'restored'}
