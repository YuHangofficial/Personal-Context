"""Local project configs: explicit preview, backup and guarded restore.

The verification helpers at the bottom answer one question the owner keeps
asking after connecting an AI: did *this* test actually reach the AI, or am I
only looking at an old read? They never look at a credential and never judge
the quality of what the AI answered.
"""
import hashlib
import json
import os
from datetime import datetime, timezone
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


def atomic_write(path, text, *, before_replace=None):
    """Write `text` beside `path`, then swap it in with a single `os.replace`.

    `before_replace` runs once the new bytes are staged and immediately before
    the swap. Staging takes time, and only the swap makes the new content
    readable, so a caller that needs to date the change must stamp it here
    rather than before staging; otherwise a client that reads the new file the
    instant it appears can end up with a read stamped earlier than the change.
    """
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + '.' + uuid.uuid4().hex + '.tmp')
    try:
        tmp.write_text(text, encoding='utf-8')
        if before_replace is not None:
            before_replace()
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
    # Date the round from the moment the old file stops being the file on disk,
    # and take that moment *inside* the write, immediately before the swap.
    # Two later moments are wrong. `written_at` after this function returns is
    # too late: a client can read the new config first, and that read belongs to
    # this round. A stamp taken before the temporary copy is staged is too
    # early in the other direction: it would date the round from before the
    # change, so a read that finished while the old config was still in place
    # (its timestamp is taken when the read completes) could be counted as
    # proof of a file it never saw. Stamping right before `os.replace` leaves
    # exactly two cases: a read that finished after the swap counts, one that
    # finished before it does not.
    stamped = {}

    def stamp_written_at():
        stamped['at'] = datetime.now(timezone.utc).isoformat()

    atomic_write(target, preview['content'], before_replace=stamp_written_at)
    written_at = stamped['at']
    # `config_written` says only what this function knows for certain: the file
    # is now on disk. A read is a separate fact, recorded by the AI's own call.
    return {'backup_id': identifier, 'status': 'config_written', 'target': str(target),
            'written_at': written_at}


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


#: The three states the owner has to be able to tell apart. The page shows these
#: exact words, so the tests can assert the same copy the user reads.
VERIFY_LABELS = {
    'read_this_round': '本轮收到读取',
    'config_written': '配置已写入',
    'not_read': '还未读',
    # A rollback closes the round. Reusing "还未读" here made the card look
    # like it was still waiting, opposite of the rollback hint below.
    'round_closed': '本轮已结束',
}

#: Told to every connection that has not read this round. Both are things the
#: owner can check themselves; neither is inferred from the AI's answer.
RESTART_HINT = ('先把客户端完全退出再重新打开：新写入的连接通常要重启后才会加载，'
                '只开一个新对话往往不够。')
SAME_NAME_HINT = ('如果项目文件夹里也有一份同名 personal-context 配置（Codex 看 .codex/config.toml，'
                  'Claude Code 看 .mcp.json），客户端可能优先读项目里的那一份。')
RECHECK_HINT = '确认之后再点一次“看看是否读到了”。'
ROLLBACK_HINT = ('这次写入的设置已经找回原来的版本，本轮验证到这里就结束了；'
                 '要重新验证，请先点“不再让它读取”，再重新“添加一个 AI”并确认连接。')

#: Where a client looks for a project-level config, relative to the project root.
PROJECT_CONFIG = {'codex': Path('.codex') / 'config.toml',
                  'claude-code': Path('.mcp.json')}


def _moment(value):
    try:
        return datetime.fromisoformat(value) if value else None
    except (TypeError, ValueError):
        return None


def read_since(round_start, last_read_at):
    """True when a read happened at or after this round's recorded start.

    A read with no recorded start still counts: the connection could not have
    been used before it existed, so calling it "not read" would be wrong.
    """
    if not last_read_at:
        return False
    if not round_start:
        return True
    started, read = _moment(round_start), _moment(last_read_at)
    if started and read:
        return read >= started
    return last_read_at >= round_start


def _defines_personal_context(path, client):
    """Whether this config file already has a `personal-context` entry.

    Only the key is inspected. The rest of the file may name a credential, and
    that part never leaves this function.
    """
    text = Path(path).read_text(encoding='utf-8')
    if client == 'codex':
        import tomlkit
        section = tomlkit.parse(text).get('mcp_servers')
    else:
        section = json.loads(text).get('mcpServers')
    return hasattr(section, '__contains__') and 'personal-context' in section


def same_name_configs(client, project_paths):
    """Project-level config files that also define a personal-context entry.

    A project file can shadow the user-level one the page just wrote, which is
    the second most common reason a fresh connection looks dead. Only paths are
    returned.
    """
    relative = PROJECT_CONFIG.get(client)
    found = []
    if not relative:
        return found
    for folder in project_paths:
        path = Path(folder) / relative
        try:
            if path.is_file() and _defines_personal_context(path, client):
                found.append(str(path))
        except Exception:  # An unreadable or malformed project file proves nothing.
            continue
    return found


def verification(client, duplicates=()):
    """Where one connection stands, in the three states the page names.

    `client` is a row from `Store.clients()`; `verify` is the round record this
    build writes when the config is applied. Nothing here reads or returns a
    credential, and nothing here judges how good the AI's answer was.
    """
    record = client.get('verify') or {}
    baseline = record.get('baseline_at')
    restored = record.get('restored_at')
    round_start = baseline or client.get('created_at')
    last_read = client.get('last_read_at')
    # `config_written` means this round actually wrote a file, and that the file
    # is still in place. A connection that only has the start marker (the config
    # write failed or never ran) is not in that state and must not be shown as
    # if a test were pending.
    written = bool(record.get('target')) and not restored
    if restored:
        # The write this round was checking was rolled back, so no read from
        # that round proves anything about a config that is no longer there.
        state = 'round_closed'
    elif read_since(round_start, last_read):
        state = 'read_this_round'
    elif written:
        state = 'config_written'
    else:
        state = 'not_read'
    target = record.get('target')
    target_key = os.path.normcase(os.path.abspath(target)) if target else None
    duplicate_paths = [p for p in duplicates
                       if os.path.normcase(os.path.abspath(p)) != target_key]
    if state == 'read_this_round':
        detail = '本轮已经收到这个连接的读取记录。'
        stuck_at = '没有卡住：这一步已经完成。'
        hints = ['这只证明它读到了配置；读到哪些内容，仍由连接时勾选的类别决定。'
                 '回答里是否真的用上了这些信息，要由你自己判断，这里不替你下结论。']
    elif state == 'config_written':
        detail = '本轮已经写入了配置，但还没有收到读取。'
        stuck_at = '卡在“等客户端实际读取”这一步。'
        hints = [RESTART_HINT, SAME_NAME_HINT, RECHECK_HINT]
    elif state == 'round_closed':
        # A closed round is finished, not stuck waiting for a write. Restart and
        # same-name hints belong to an open "config_written" wait; after a
        # rollback the only next step is to write again.
        detail = '这次写入的设置已经找回原来的版本，本轮验证结束了。'
        stuck_at = '本轮验证已结束：设置已找回。'
        hints = [ROLLBACK_HINT]
    else:
        if baseline:
            detail = '这次连接建立后，配置还没有确认写入，也还没有收到读取。'
        else:
            detail = '这个连接还没有读取记录，也没有找到本轮验证的起点。'
        stuck_at = '卡在“配置是否已经写入”这一步。'
        hints = [
            '请重新走一次“添加一个 AI”，确认后再按下面的提示操作。',
            RESTART_HINT, SAME_NAME_HINT, RECHECK_HINT]
    # Same-name project files only matter while a written config is still in
    # place and might be shadowed. A rolled-back round has nothing left to
    # shadow.
    if duplicate_paths and not restored:
        hints.insert(0, '这些项目里也有同名个人上下文配置，客户端可能优先读它们：'
                        + '、'.join(duplicate_paths) + '。')
    return {'state': state, 'label': VERIFY_LABELS[state], 'detail': detail,
            'stuck_at': stuck_at, 'hints': hints,
            'baseline_at': baseline, 'last_read_at': last_read,
            'read_this_round': state == 'read_this_round',
            'config_written': written, 'target': target,
            'restored_at': restored,
            'same_name_configs': duplicate_paths}
