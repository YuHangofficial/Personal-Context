"""First-connection verification states and their user-facing labels.

These tests assert the same Chinese labels and hints the connection page shows.
Nothing here inspects a credential or judges answer quality.
"""
import json
import shutil
import sqlite3
import subprocess
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from pac import connections
from pac.profile import Store
from pac.web import create_app

ROOT = Path(__file__).resolve().parents[1]


def login(client):
    headers = {'Origin': 'http://127.0.0.1:8798'}
    response = client.post('/api/login', json={'secret': 'test-local-secret'}, headers=headers)
    assert response.status_code == 200
    headers['X-CSRF-Token'] = response.json()['csrf']
    return headers


def test_read_since_respects_round_start():
    assert connections.read_since('2026-01-02T00:00:00+00:00', '2026-01-03T00:00:00+00:00')
    assert not connections.read_since('2026-01-02T00:00:00+00:00', '2026-01-01T00:00:00+00:00')
    assert not connections.read_since('2026-01-02T00:00:00+00:00', None)
    assert connections.read_since(None, '2026-01-01T00:00:00+00:00')


def test_verification_three_states_and_hints():
    written = {
        'name': 'codex',
        'created_at': '2026-01-01T00:00:00+00:00',
        'last_read_at': None,
        'verify': {
            'baseline_at': '2026-01-02T00:00:00+00:00',
            'target': r'C:\Users\demo\.codex\config.toml',
            'backup_id': 'b1',
        },
    }
    pending = connections.verification(written)
    assert pending['state'] == 'config_written'
    assert pending['label'] == '配置已写入'
    assert pending['stuck_at'] == '卡在“等客户端实际读取”这一步。'
    assert connections.RESTART_HINT in pending['hints']
    assert connections.SAME_NAME_HINT in pending['hints']
    assert connections.RECHECK_HINT in pending['hints']

    read = dict(written, last_read_at='2026-01-03T00:00:00+00:00')
    done = connections.verification(read)
    assert done['state'] == 'read_this_round'
    assert done['label'] == '本轮收到读取'
    assert done['stuck_at'] == '没有卡住：这一步已经完成。'
    assert '不替你下结论' in done['hints'][0]

    stale = dict(written, last_read_at='2026-01-01T12:00:00+00:00')
    assert connections.verification(stale)['state'] == 'config_written'

    bare = {'name': 'codex', 'created_at': '2026-01-01T00:00:00+00:00',
            'last_read_at': None, 'verify': {'baseline_at': '2026-01-02T00:00:00+00:00'}}
    not_written = connections.verification(bare)
    assert not_written['state'] == 'not_read'
    assert not_written['label'] == '还未读'
    assert not_written['stuck_at'] == '卡在“配置是否已经写入”这一步。'
    assert connections.RESTART_HINT in not_written['hints']

    rolled_back = {
        'name': 'codex',
        'created_at': '2026-01-01T00:00:00+00:00',
        'last_read_at': '2026-01-03T00:00:00+00:00',
        'verify': {
            'baseline_at': '2026-01-02T00:00:00+00:00',
            'target': None,
            'backup_id': 'b1',
            'restored_at': '2026-01-04T00:00:00+00:00',
        },
    }
    closed = connections.verification(rolled_back, [r'C:\Users\demo\repo\.codex\config.toml'])
    assert closed['state'] == 'round_closed'
    assert closed['label'] == '本轮已结束'
    assert closed['config_written'] is False
    assert closed['stuck_at'] == '本轮验证已结束：设置已找回。'
    assert closed['hints'] == [connections.ROLLBACK_HINT]
    assert connections.RESTART_HINT not in closed['hints']
    assert connections.SAME_NAME_HINT not in closed['hints']
    # Paths stay in the payload for diagnostics; they must not look like a live
    # "why has it not read" tip after the write was rolled back.
    assert closed['same_name_configs'] == [r'C:\Users\demo\repo\.codex\config.toml']


def test_same_name_configs_lists_shadowing_project_files(tmp_path):
    project = tmp_path / 'repo'
    (project / '.codex').mkdir(parents=True)
    (project / '.codex' / 'config.toml').write_text(
        '[mcp_servers.personal-context]\ncommand = "x"\n', encoding='utf-8')
    (project / '.mcp.json').write_text(
        json.dumps({'mcpServers': {'personal-context': {'command': 'x'}}}), encoding='utf-8')
    empty = tmp_path / 'empty'
    empty.mkdir()
    (empty / '.mcp.json').write_text(json.dumps({'mcpServers': {'other': {}}}), encoding='utf-8')

    assert connections.same_name_configs('codex', [str(project), str(empty)]) == [
        str(project / '.codex' / 'config.toml')]
    assert connections.same_name_configs('claude-code', [str(project)]) == [
        str(project / '.mcp.json')]
    assert connections.same_name_configs('codex', [str(empty)]) == []


def test_verification_names_duplicate_paths_without_repeating_target(tmp_path):
    target = tmp_path / 'home' / '.mcp.json'
    target.parent.mkdir(parents=True)
    target.write_text(json.dumps({'mcpServers': {'personal-context': {}}}), encoding='utf-8')
    project = tmp_path / 'repo' / '.mcp.json'
    project.parent.mkdir(parents=True)
    project.write_text(json.dumps({'mcpServers': {'personal-context': {}}}), encoding='utf-8')
    client = {
        'name': 'claude-code',
        'created_at': '2026-01-01T00:00:00+00:00',
        'last_read_at': None,
        'verify': {'baseline_at': '2026-01-02T00:00:00+00:00', 'target': str(target)},
    }
    result = connections.verification(client, [str(target), str(project)])
    assert result['same_name_configs'] == [str(project)]
    assert str(project) in result['hints'][0]
    assert str(target) not in result['hints'][0]


@pytest.fixture
def app_client(tmp_path):
    return TestClient(create_app(tmp_path, 'test-local-secret', test_mode=True),
                      base_url='http://127.0.0.1:8798')


def test_connect_apply_exposes_round_verification_then_read(app_client, tmp_path):
    headers = login(app_client)
    preview = app_client.post('/api/action/connect-preview', json={
        'client': 'claude-code', 'can_write': True,
        'categories': ['profile.background'],
    }, headers=headers)
    assert preview.status_code == 200
    applied = app_client.post('/api/action/connect-apply', json={
        'preview_id': preview.json()['preview_id']}, headers=headers)
    assert applied.status_code == 200
    body = applied.json()
    assert body['status'] == 'config_written'
    assert body['verification']['state'] == 'config_written'
    assert body['verification']['label'] == '配置已写入'
    assert connections.RESTART_HINT in body['verification']['hints']
    assert 'pcp_' not in json.dumps(body['verification'], ensure_ascii=False)

    state = app_client.get('/api/state').json()
    row = next(c for c in state['clients'] if c['id'] == preview.json()['client_id'])
    assert row['verification']['state'] == 'config_written'
    assert row['verification']['label'] == '配置已写入'
    assert row['verification']['stuck_at'] == '卡在“等客户端实际读取”这一步。'

    token = (tmp_path / 'credentials' / (preview.json()['client_id'] + '.key')) \
        .read_text(encoding='utf-8').strip()
    Store(tmp_path).profile(token)
    after = app_client.get('/api/state').json()
    row = next(c for c in after['clients'] if c['id'] == preview.json()['client_id'])
    assert row['verification']['state'] == 'read_this_round'
    assert row['verification']['label'] == '本轮收到读取'
    assert row['verification']['read_this_round'] is True


def test_restore_drops_written_claim_and_same_name_hint_appears(app_client, tmp_path):
    headers = login(app_client)
    project_path = tmp_path / 'shadow-project'
    project_path.mkdir()
    (project_path / '.mcp.json').write_text(
        json.dumps({'mcpServers': {'personal-context': {'command': 'other'}}}),
        encoding='utf-8')
    project_id = app_client.post('/api/action/project', json={
        'name': 'Shadow', 'path': str(project_path)}, headers=headers).json()['id']
    assert project_id

    preview = app_client.post('/api/action/connect-preview', json={
        'client': 'claude-code', 'can_write': True,
        'categories': ['profile.background'],
    }, headers=headers).json()
    applied = app_client.post('/api/action/connect-apply', json={
        'preview_id': preview['preview_id']}, headers=headers).json()
    assert applied['verification']['state'] == 'config_written'
    # Locators may normalize drive/letter case on Windows; match on the folder name.
    assert any('shadow-project' in path.lower()
               for path in applied['verification']['same_name_configs'])
    assert any('shadow-project' in hint.lower()
               for hint in applied['verification']['hints'])

    restored = app_client.post('/api/action/restore-config', json={
        'backup_id': applied['backup_id']}, headers=headers)
    assert restored.status_code == 200
    body = restored.json()
    assert body['client_id'] == preview['client_id']
    assert body['verification']['state'] == 'round_closed'
    assert body['verification']['label'] == '本轮已结束'
    assert body['verification']['stuck_at'] == '本轮验证已结束：设置已找回。'
    assert connections.ROLLBACK_HINT in body['verification']['hints']
    assert connections.RESTART_HINT not in body['verification']['hints']
    row = next(c for c in app_client.get('/api/state').json()['clients']
               if c['id'] == preview['client_id'])
    assert row['verification']['state'] == 'round_closed'
    assert row['verification']['label'] == '本轮已结束'
    assert row['verification']['config_written'] is False
    assert row['verification']['stuck_at'] == '本轮验证已结束：设置已找回。'
    assert row['verification']['restored_at']


def test_old_read_before_rewrite_is_not_this_round(tmp_path):
    """An earlier read must not look like a successful test of a fresh write."""
    root = tmp_path / 'data'
    store = Store(root)
    connected = store.connect_user('codex', False, ['profile.goals'])
    with store.db() as db:
        db.execute('UPDATE clients SET last_read_at=? WHERE id=?',
                   ('2026-01-01T00:00:00+00:00', connected['id']))
    home = root / 'home'
    home.mkdir()
    planned = connections.plan(root, 'codex', None, connected['id'], user_level=True, home=home)
    result = connections.apply(root, planned)
    store.mark_config_written(connected['id'], result['target'], result['backup_id'],
                              baseline_at=result['written_at'])
    row = next(c for c in store.clients() if c['id'] == connected['id'])
    status = connections.verification(row)
    assert status['state'] == 'config_written'
    assert status['label'] == '配置已写入'
    assert row['last_read_at'] == '2026-01-01T00:00:00+00:00'


# --------------------------------------------------------------------------- #
# The three ways the first-connection verdict used to come out wrong
# --------------------------------------------------------------------------- #

@pytest.fixture
def round_root(tmp_path):
    """A data directory whose client home and credentials are both synthetic."""
    return tmp_path / 'data'


@pytest.fixture
def round_client(round_root):
    return TestClient(create_app(round_root, 'test-local-secret', test_mode=True),
                      base_url='http://127.0.0.1:8798')


def preview_connection(client, headers, name='claude-code'):
    response = client.post('/api/action/connect-preview', json={
        'client': name, 'can_write': True, 'categories': ['profile.background'],
    }, headers=headers)
    assert response.status_code == 200, response.text
    return response.json()


def apply_preview(client, headers, preview_id):
    response = client.post('/api/action/connect-apply',
                           json={'preview_id': preview_id}, headers=headers)
    assert response.status_code == 200, response.text
    return response.json()


def read_as_client(root, client_id):
    """A real read through the connection's own credential, as the AI would do."""
    token = (Path(root) / 'credentials' / (client_id + '.key')).read_text(
        encoding='utf-8').strip()
    Store(root).profile(token)


def verification_of(client, client_id):
    return next(c['verification'] for c in client.get('/api/state').json()['clients']
                if c['id'] == client_id)


def test_apply_names_the_connection_it_wrote(round_client, round_root):
    """Bug: writing A could show B's older success in the verification box.

    The page used to fill that box from `selectedClient`, which every connection
    card rewrites when its own "试试它是否认识我" is clicked. This pins the
    server half of the contract: the write answers for the connection it wrote.
    """
    headers = login(round_client)
    first = preview_connection(round_client, headers)
    applied_first = apply_preview(round_client, headers, first['preview_id'])
    read_as_client(round_root, first['client_id'])
    assert verification_of(round_client, first['client_id'])['state'] == 'read_this_round'

    # The owner now previews a second connection and confirms it while the first
    # connection's card was the last thing clicked.
    second = preview_connection(round_client, headers, 'codex')
    applied_second = apply_preview(round_client, headers, second['preview_id'])

    assert applied_second['client_id'] == second['client_id']
    assert applied_second['verification']['state'] == 'config_written'
    assert applied_second['verification']['label'] == '配置已写入'
    assert connections.RESTART_HINT in applied_second['verification']['hints']
    # A's own round is still pending; B keeps the read it really had.
    assert verification_of(round_client, second['client_id'])['state'] == 'config_written'
    assert verification_of(round_client, first['client_id'])['state'] == 'read_this_round'
    assert applied_first['backup_id'] != applied_second['backup_id']


def test_the_apply_handler_pins_the_connection_it_wrote():
    """The browser side of the same bug, pinned at its cause.

    A behaviour test for this needs a browser; the intent is that the id comes
    from the preview (and the server's answer), never from a card-clicked global.
    """
    source = (ROOT / 'pac' / 'static' / 'app.js').read_text(encoding='utf-8')
    handler = source.split("$('connect-apply').onclick", 1)[1].split("$('copy').onclick", 1)[0]
    assert 'preview.client_id' in handler, 'the written connection is the preview one'
    assert 'result.client_id' in handler, 'the server names the connection it wrote'
    assert 'find(c => c.id === selectedClient)' not in handler, \
        'a card click must not decide which connection the write answers for'


def test_the_restore_handler_pins_the_connection_it_rolled_back():
    """Same class of bug on rollback: the backup, not the last card click."""
    source = (ROOT / 'pac' / 'static' / 'app.js').read_text(encoding='utf-8')
    handler = source.split("$('config-restore').onclick", 1)[1].split(
        '/* ── External sources', 1)[0]
    assert 'restored.client_id' in handler, 'the server names the rolled-back connection'
    request = handler.split('await act(', 1)[1].split('await refresh()', 1)[0]
    assert 'backup_id:' in request
    assert 'client_id:' not in request and 'selectedClient' not in request
    assert 'find(c => c.id === selectedClient)' not in handler, \
        'a card click must not decide which connection the restore answers for'
    assert '本轮验证已结束' in handler
    assert '不再让它读取' in handler
    assert '本轮验证记录没对上' in handler


def test_tweaking_the_add_form_keeps_the_open_verification_target():
    """Changing the add-AI form must not forget which connection is being checked."""
    source = (ROOT / 'pac' / 'static' / 'app.js').read_text(encoding='utf-8')
    invalidate = source.split('function invalidatePreview()', 1)[1].split(
        "$('client').onchange", 1)[0]
    assert 'selectedClient = null' not in invalidate
    assert 'preview = null' in invalidate


def test_check_falls_back_to_the_only_active_connection_or_asks():
    """Without a pinned card, check may use the sole active connection — never silence."""
    source = (ROOT / 'pac' / 'static' / 'app.js').read_text(encoding='utf-8')
    handler = source.split("$('check').onclick", 1)[1].split(
        "$('config-restore').onclick", 1)[0]
    assert 'active.length === 1' in handler
    assert '试试它是否认识我' in handler


APPLY_HARNESS = r"""
const vm = require('node:vm');
const fs = require('node:fs');
const app = fs.readFileSync('pac/static/app.js', 'utf8');
const elements = new Map();
const $ = id => { if (!elements.has(id)) elements.set(id, { scrollIntoView() {} }); return elements.get(id); };
const el = (tag, text, parent) => { const node = { tag, text, children: [] }; (parent.children ??= []).push(node); return node; };
const clear = node => (node.children = [], node);
const ver = (state, label) => ({ state, label, detail: 'detail', stuck_at: 'step', hints: [] });
const a = { id: 'A', verification: ver('config_written', 'CONFIG_WRITTEN_A') };
const b = { id: 'B', verification: ver('read_this_round', 'READ_THIS_ROUND_B') };
const ctx = {
  $, clear, el, state: { clients: [a, b] }, refresh: async () => {}, run: f => f(), tell() {},
  act: async (action, data) => {
    if (action !== 'connect-apply' || data.preview_id !== 'preview-A') throw Error('wrong apply');
    return { client_id: 'A', verification: a.verification, backup_id: 'backup-A' };
  },
};
vm.createContext(ctx);
const slice = (from, to) => app.slice(app.indexOf(from), app.indexOf(to));
vm.runInContext(slice('function verificationTone', 'function renderClients')
  + 'let preview = { preview_id: "preview-A", client_id: "A" }; let selectedClient = "A";', ctx);
vm.runInContext(slice("$('connect-apply').onclick", "$('copy').onclick"), ctx);
// The owner previews A, clicks B's "试试它是否认识我", then confirms A.
vm.runInContext('selectedClient = "B"; showVerification(state.clients[1]);', ctx);
$('connect-apply').onclick().then(() => {
  const shown = $('verify-status').children[0].children[0].text;
  console.log(JSON.stringify({ applied: 'A', shown, backup: $('config-backup').value }));
  process.exit(shown === 'CONFIG_WRITTEN_A' && $('config-backup').value === 'backup-A' ? 0 : 1);
});
"""


def test_the_page_shows_the_written_connection_even_after_clicking_another(
        tmp_path, capsys):
    """Runs the real apply handler: a click on B must not relabel A's write."""
    node = shutil.which('node')
    if not node:
        pytest.skip('node is not installed; the source check above still applies')
    harness = tmp_path / 'apply_harness.cjs'
    harness.write_text(APPLY_HARNESS, encoding='utf-8')
    try:
        done = subprocess.run([node, str(harness)], cwd=str(ROOT),
                              capture_output=True, text=True, timeout=120)
    except OSError as error:
        pytest.skip(f'node cannot be started here: {error}')
    assert done.returncode == 0, done.stdout + done.stderr
    assert '"shown":"CONFIG_WRITTEN_A"' in done.stdout.replace(' ', '')


RESTORE_HARNESS = r"""
const vm = require('node:vm');
const fs = require('node:fs');
const app = fs.readFileSync('pac/static/app.js', 'utf8');
const elements = new Map();
const $ = id => { if (!elements.has(id)) elements.set(id, {
  scrollIntoView() {}, hidden: id === 'verify-step' ? false : undefined, value: '',
}); return elements.get(id); };
const el = (tag, text, parent) => { const node = { tag, text, children: [] }; (parent.children ??= []).push(node); return node; };
const clear = node => (node.children = [], node);
const ver = (state, label) => ({ state, label, detail: 'detail', stuck_at: 'step', hints: [] });
const a = { id: 'A', verification: ver('not_read', 'RESTORED_A') };
const b = { id: 'B', verification: ver('read_this_round', 'READ_THIS_ROUND_B') };
$('config-backup').value = 'backup-A';
$('verify-step').hidden = false;
const ctx = {
  $, clear, el, state: { clients: [a, b] }, refresh: async () => {}, run: f => f(), tell() {},
  act: async (action, data) => {
    if (action !== 'restore-config' || data.backup_id !== 'backup-A') throw Error('wrong restore');
    if ('client_id' in data) throw Error('restore must use the backup alone');
    return { client_id: 'A', verification: a.verification };
  },
};
vm.createContext(ctx);
const slice = (from, to) => app.slice(app.indexOf(from), app.indexOf(to));
vm.runInContext(slice('function verificationTone', 'function renderClients')
  + 'let preview = null; let selectedClient = "A";', ctx);
vm.runInContext(slice("$('config-restore').onclick", '/* ── External sources'), ctx);
// The owner restores A's backup after clicking B's "试试它是否认识我".
vm.runInContext('selectedClient = "B"; showVerification(state.clients[1]);', ctx);
$('config-restore').onclick().then(() => {
  const shown = $('verify-status').children[0].children[0].text;
  const selected = vm.runInContext('selectedClient', ctx);
  console.log(JSON.stringify({ restored: 'A', shown, selected }));
  process.exit(shown === 'RESTORED_A' && selected === 'A' ? 0 : 1);
});
"""


def test_the_page_shows_the_restored_connection_even_after_clicking_another(
        tmp_path):
    """Runs the real restore handler: a click on B must not relabel A's rollback."""
    node = shutil.which('node')
    if not node:
        pytest.skip('node is not installed; the source check above still applies')
    harness = tmp_path / 'restore_harness.cjs'
    harness.write_text(RESTORE_HARNESS, encoding='utf-8')
    try:
        done = subprocess.run([node, str(harness)], cwd=str(ROOT),
                              capture_output=True, text=True, timeout=120)
    except OSError as error:
        pytest.skip(f'node cannot be started here: {error}')
    assert done.returncode == 0, done.stdout + done.stderr
    assert '"shown":"RESTORED_A"' in done.stdout.replace(' ', '')


def test_read_landing_right_after_the_write_counts_for_this_round(
        round_client, round_root, monkeypatch):
    """Bug: the round started at the save, so a read a few ms earlier was lost.

    The reproduction inserts a real read between the file write and the moment
    the app saves the round's start - exactly what a fast client does.
    """
    headers = login(round_client)
    preview = preview_connection(round_client, headers)
    original = connections.apply
    interleaved = {}

    def apply_then_read(*args, **kwargs):
        result = original(*args, **kwargs)
        assert Path(result['target']).is_file()
        read_as_client(round_root, preview['client_id'])
        interleaved['read'] = True
        return result

    monkeypatch.setattr(connections, 'apply', apply_then_read)
    applied = apply_preview(round_client, headers, preview['preview_id'])
    assert interleaved.get('read'), 'the reproduction must actually insert a read'

    assert applied['verification']['state'] == 'read_this_round'
    assert applied['verification']['label'] == '本轮收到读取'
    row = verification_of(round_client, preview['client_id'])
    assert row['state'] == 'read_this_round'
    assert row['label'] == '本轮收到读取'
    assert row['read_this_round'] is True


def test_restore_closes_the_round_instead_of_keeping_the_old_success(
        round_client, round_root):
    """Bug: after a rollback the target file was gone but the page still said
    "本轮收到读取", because only the written flag was dropped."""
    headers = login(round_client)
    preview = preview_connection(round_client, headers)
    applied = apply_preview(round_client, headers, preview['preview_id'])
    read_as_client(round_root, preview['client_id'])
    assert verification_of(round_client, preview['client_id'])['state'] == 'read_this_round'

    restored = round_client.post('/api/action/restore-config', json={
        'backup_id': applied['backup_id']}, headers=headers)
    assert restored.status_code == 200
    assert not Path(applied['target']).exists()

    body = restored.json()
    assert body['client_id'] == preview['client_id']
    assert body['verification']['state'] == 'round_closed'
    assert body['verification']['label'] == '本轮已结束'
    assert body['verification']['config_written'] is False

    row = verification_of(round_client, preview['client_id'])
    assert row['state'] == 'round_closed'
    assert row['label'] == '本轮已结束'
    assert row['read_this_round'] is False
    assert row['config_written'] is False
    assert row['target'] is None
    assert connections.ROLLBACK_HINT in row['hints']
    assert connections.RESTART_HINT not in row['hints']
    assert row['stuck_at'] == '本轮验证已结束：设置已找回。'


def test_a_read_after_the_rollback_does_not_reopen_the_round(round_client, round_root):
    """A rollback ends the round; only a new write starts another one."""
    headers = login(round_client)
    preview = preview_connection(round_client, headers)
    applied = apply_preview(round_client, headers, preview['preview_id'])
    read_as_client(round_root, preview['client_id'])
    round_client.post('/api/action/restore-config',
                      json={'backup_id': applied['backup_id']}, headers=headers)

    read_as_client(round_root, preview['client_id'])
    row = verification_of(round_client, preview['client_id'])
    assert row['state'] == 'round_closed'
    assert row['label'] == '本轮已结束'
    assert row['read_this_round'] is False
    assert row['config_written'] is False


def test_re_add_after_restore_needs_revoke_first(round_client, round_root):
    """Rollback leaves the connection active; '添加一个 AI' is blocked until revoke."""
    headers = login(round_client)
    preview = preview_connection(round_client, headers)
    applied = apply_preview(round_client, headers, preview['preview_id'])
    restored = round_client.post('/api/action/restore-config',
                                 json={'backup_id': applied['backup_id']}, headers=headers)
    assert restored.status_code == 200
    assert '不再让它读取' in connections.ROLLBACK_HINT
    assert connections.ROLLBACK_HINT in restored.json()['verification']['hints']

    blocked = round_client.post('/api/action/connect-preview', json={
        'client': 'claude-code', 'can_write': True,
        'categories': ['profile.background'],
    }, headers=headers)
    assert blocked.status_code == 400
    assert '已连接' in blocked.json()['error']

    assert round_client.post('/api/action/revoke', json={'id': preview['client_id']},
                             headers=headers).status_code == 200
    again = preview_connection(round_client, headers)
    assert again['client_id'] != preview['client_id']
    second = apply_preview(round_client, headers, again['preview_id'])
    assert second['verification']['state'] == 'config_written'
    assert second['verification']['restored_at'] is None


def test_a_new_write_after_rollback_reopens_the_round(round_root):
    """Only another config write clears restored_at and starts a fresh wait.

    The page's "添加一个 AI" path creates a new connection id after a revoke; the
    store contract that matters here is the same row: a later write must reopen
    that round and leave the pre-rollback read outside it.
    """
    store = Store(round_root)
    connected = store.connect_user('claude-code', False, ['profile.goals'])
    keys = round_root / 'credentials'
    keys.mkdir(parents=True)
    (keys / (connected['id'] + '.key')).write_text(connected['token'], encoding='utf-8')
    home = round_root / 'home'
    home.mkdir()
    planned = connections.plan(round_root, 'claude-code', None, connected['id'],
                               user_level=True, home=home)
    first = connections.apply(round_root, planned)
    store.mark_config_written(connected['id'], first['target'], first['backup_id'],
                              baseline_at=first['written_at'])
    read_as_client(round_root, connected['id'])
    store.mark_config_restored(first['backup_id'])
    closed = next(c for c in store.clients() if c['id'] == connected['id'])
    assert connections.verification(closed)['state'] == 'round_closed'
    assert connections.verification(closed)['label'] == '本轮已结束'
    assert closed['verify']['restored_at']

    planned_again = connections.plan(round_root, 'claude-code', None, connected['id'],
                                     user_level=True, home=home)
    second = connections.apply(round_root, planned_again)
    store.mark_config_written(connected['id'], second['target'], second['backup_id'],
                              baseline_at=second['written_at'])
    row = next(c for c in store.clients() if c['id'] == connected['id'])
    status = connections.verification(row)
    assert row['verify']['restored_at'] is None
    assert status['state'] == 'config_written'
    assert status['label'] == '配置已写入'
    assert status['restored_at'] is None
    assert connections.RESTART_HINT in status['hints']
    assert connections.ROLLBACK_HINT not in status['hints']
    # The read from the closed round must not skip the new wait.
    assert status['read_this_round'] is False
    assert row['last_read_at'] is not None


def test_an_old_database_keeps_its_rows_and_gains_the_rollback_marker(tmp_path):
    """`CREATE TABLE IF NOT EXISTS` cannot add a column, so the older table is
    upgraded in place; no verification row is thrown away to get the flag."""
    root = tmp_path / 'data'
    store = Store(root)
    connected = store.connect_user('codex', False, ['profile.goals'])
    store.mark_config_written(connected['id'], str(tmp_path / 'config.toml'), 'b' * 32)
    # Rebuild the table the way an e8dee70 database has it: no `restored_at`.
    with sqlite3.connect(root / 'memory.sqlite3') as db:
        db.execute('DROP TABLE verify_state')
        db.execute('CREATE TABLE verify_state(client TEXT PRIMARY KEY,'
                   'baseline_at TEXT NOT NULL,target TEXT,backup_id TEXT)')
        db.execute('INSERT INTO verify_state VALUES(?,?,?,?)',
                   (connected['id'], '2026-01-02T00:00:00+00:00', str(tmp_path / 'config.toml'), 'b' * 32))

    reopened = Store(root)
    row = next(c for c in reopened.clients() if c['id'] == connected['id'])
    assert row['verify']['baseline_at'] == '2026-01-02T00:00:00+00:00'
    assert row['verify']['restored_at'] is None
    assert row['verify']['read_in_round'] is None
    assert connections.verification(row)['state'] == 'config_written'
    reopened.profile(connected['token'])
    row = next(c for c in reopened.clients() if c['id'] == connected['id'])
    assert connections.verification(row)['state'] == 'read_this_round'


def test_the_main_step_asks_for_a_full_restart_not_a_new_conversation():
    """Item: the step copy contradicted its own restart hint."""
    html = (ROOT / 'pac' / 'static' / 'index.html').read_text(encoding='utf-8')
    step = html.split('id="verify-step"', 1)[1].split('id="verify-status"', 1)[0]
    assert '开始一次新对话' not in step
    assert '完全退出' in step
    assert '重新打开' in step
    assert '开始一次新对话' not in html
    # The hint and the step must not give different instructions.
    assert '完全退出' in connections.RESTART_HINT
    assert '只开一个新对话往往不够' in connections.RESTART_HINT
    assert '只开一个新对话通常不够' in step


# --------------------------------------------------------------------------- #
# The two windows the second-pass review could still drive a wrong verdict through
# --------------------------------------------------------------------------- #

@pytest.mark.parametrize('record_failure', [False, True], ids=['recorded', 'record_failed'])
@pytest.mark.parametrize('read_side', ['before', 'after'])
def test_read_on_either_side_of_the_real_replace(
        round_client, round_root, monkeypatch, read_side, record_failure):
    headers = login(round_client)
    target = round_root / 'test-client-home' / '.claude.json'
    target.parent.mkdir()
    target.write_text('{"mcpServers": {}, "existing": true}\n', encoding='utf-8')
    preview = preview_connection(round_client, headers)
    assert Path(preview['target']) == target
    real_replace = connections.os.replace
    observed = []

    def replace(src, dst):
        if Path(dst) != target:
            return real_replace(src, dst)
        new = Path(src).read_bytes()
        previous = target.read_bytes()
        assert previous != new
        if read_side == 'before':
            read_as_client(round_root, preview['client_id'])
            observed.append(target.read_bytes())
            assert observed[-1] == previous
        real_replace(src, dst)
        if read_side == 'after':
            assert target.read_bytes() == new
            read_as_client(round_root, preview['client_id'])
            observed.append(target.read_bytes())
            assert observed[-1] == new

    def unavailable(*args, **kwargs):
        raise sqlite3.OperationalError('synthetic lock')

    if record_failure:
        monkeypatch.setattr(Store, 'mark_config_written', unavailable)
    monkeypatch.setattr(connections.os, 'replace', replace)
    applied = apply_preview(round_client, headers, preview['preview_id'])
    assert applied.get('round_record_failed', False) == record_failure
    assert len(observed) == 1
    assert (observed[0] == target.read_bytes()) == (read_side == 'after')
    expected = 'config_written' if read_side == 'before' else 'read_this_round'
    row = verification_of(round_client, preview['client_id'])
    for verification in (applied['verification'], row):
        assert verification['state'] == expected
        assert verification['label'] == connections.VERIFY_LABELS[expected]
        assert verification['read_this_round'] == (read_side == 'after')
        assert verification['last_read_at']


CHECK_IN_FLIGHT_HARNESS = r"""
const vm = require('node:vm');
const fs = require('node:fs');
const app = fs.readFileSync('pac/static/app.js', 'utf8');
const elements = new Map();
const $ = id => {
  if (!elements.has(id)) elements.set(id, {
    scrollIntoView() {}, children: [], hidden: false, textContent: '', value: '',
  });
  return elements.get(id);
};
const el = (tag, text, parent) => { const node = { tag, text, children: [] }; (parent.children ??= []).push(node); return node; };
const clear = node => (node.children = [], node);
const ver = (state, label) => ({ state, label, detail: 'detail', stuck_at: 'step', hints: [] });
const a = { id: 'A', name: 'codex', project: null, revoked: 0, verification: ver('config_written', 'CONFIG_WRITTEN_A') };
const b = { id: 'B', name: 'claude-code', project: null, revoked: 0, verification: ver('read_this_round', 'READ_THIS_ROUND_B') };
let release;
const gate = new Promise(resolve => { release = resolve; });
const ctx = {
  $, clear, el, state: { clients: [a, b] }, run: f => f(), tell() {},
  refresh: async () => { await gate; },
  act: async () => { throw Error('the check handler must not call an action'); },
};
vm.createContext(ctx);
const slice = (from, to) => app.slice(app.indexOf(from), app.indexOf(to));
vm.runInContext(slice('function verificationTone', 'function renderClients')
  + 'let preview = null; let selectedClient = "A";', ctx);
vm.runInContext(slice("$('check').onclick", "$('config-restore').onclick"), ctx);
// A's box says "配置已写入"; the owner clicks "看看是否读到了" and the refresh hangs.
const pending = $('check').onclick();
// While that request is still in flight, the owner clicks B's verified card.
vm.runInContext('selectedClient = "B"; showVerification(state.clients[1]);', ctx);
const during = $('verify-status').children[0].children[0].text;
release();
pending.then(() => {
  const shown = $('verify-status').children[0].children[0].text;
  const selected = vm.runInContext('selectedClient', ctx);
  console.log(JSON.stringify({ requested: 'A', during, shown, selected }));
  process.exit(during === 'READ_THIS_ROUND_B' && shown === 'CONFIG_WRITTEN_A' && selected === 'A' ? 0 : 1);
}, error => {
  console.log(JSON.stringify({ error: String(error && error.message) }));
  process.exit(1);
});
"""


def test_check_answers_for_the_connection_it_was_started_from(tmp_path):
    """Bug: "看看是否读到了" switched connection while the request was in flight.

    The click must pin the connection before the first await: `refresh()` takes a
    round trip, and a click on another card during it used to repoint the lookup,
    so a check started from A reported B's read as A's result. The harness pauses
    the refresh on purpose and asserts the box the owner is looking at, not only
    the final state after everything settled.
    """
    node = shutil.which('node')
    if not node:
        pytest.skip('node is not installed; the source check above still applies')
    harness = tmp_path / 'check_in_flight_harness.cjs'
    harness.write_text(CHECK_IN_FLIGHT_HARNESS, encoding='utf-8')
    try:
        done = subprocess.run([node, str(harness)], cwd=str(ROOT),
                              capture_output=True, text=True, timeout=120)
    except OSError as error:
        pytest.skip(f'node cannot be started here: {error}')
    assert done.returncode == 0, done.stdout + done.stderr
    assert '"shown":"CONFIG_WRITTEN_A"' in done.stdout.replace(' ', '')


def test_the_check_handler_pins_its_connection_before_awaiting_the_refresh():
    """Cheap guard on the ordering the harness above depends on."""
    source = (ROOT / 'pac' / 'static' / 'app.js').read_text(encoding='utf-8')
    handler = source.split("$('check').onclick", 1)[1].split(
        "$('config-restore').onclick", 1)[0]
    pin = handler.index('const targetId = selectedClient')
    assert pin < handler.index('await refresh()'), \
        'the connection must be pinned before the request starts'
    assert 'c.id === targetId' in handler
    assert 'find(c => c.id === selectedClient)' not in handler, \
        'the lookup must not re-read the card-clicked global after the await'
    assert '已经不在了' in handler, \
        'a missing pinned connection must be reported, not replaced by another'


PREVIEW_TARGET_HARNESS = r"""
const vm = require('node:vm');
const fs = require('node:fs');
const app = fs.readFileSync('pac/static/app.js', 'utf8');
const elements = new Map();
const $ = id => {
  if (!elements.has(id)) elements.set(id, {
    scrollIntoView() {}, children: [], hidden: false, textContent: '', value: '',
    checked: true, disabled: false, querySelectorAll: () => [{ value: 'profile.background' }],
  });
  return elements.get(id);
};
const el = (tag, text, parent) => { const node = { tag, text, children: [] }; (parent.children ??= []).push(node); return node; };
const clear = node => (node.children = [], node);
const ver = (state, label) => ({ state, label, detail: 'detail', stuck_at: 'step', hints: [] });
const a = { id: 'A', name: 'codex', project: null, revoked: 0, verification: ver('config_written', 'CONFIG_WRITTEN_A') };
const b = { id: 'B', name: 'claude-code', project: null, revoked: 0, verification: ver('read_this_round', 'READ_THIS_ROUND_B') };
const ctx = {
  $, clear, el, state: { clients: [a, b] }, refresh: async () => {}, run: f => f(), tell() {},
  act: async action => {
    if (action !== 'connect-preview') throw Error('unexpected action ' + action);
    return { preview_id: 'preview-C', client_id: 'C-pending',
             target: 'C:\\Users\\demo\\.codex\\config.toml', content: 'previewed',
             replaces_personal_context: false };
  },
};
vm.createContext(ctx);
const slice = (from, to) => app.slice(app.indexOf(from), app.indexOf(to));
vm.runInContext(slice('function verificationTone', 'function renderClients')
  + 'let preview = null; let selectedClient = "B";', ctx);
vm.runInContext(slice("$('connect-preview').onclick", "$('connect-apply').onclick")
  + slice("$('check').onclick", "$('config-restore').onclick"), ctx);
(async () => {
  // B's verification area is open.
  vm.runInContext('showVerification(state.clients[1]);', ctx);
  const opened = $('verify-status').children[0].children[0].text;
  // The owner previews another AI and then edits the add-AI form.
  await $('connect-preview').onclick();
  vm.runInContext('invalidatePreview();', ctx);
  const pinned = vm.runInContext('selectedClient', ctx);
  // A check must still answer for B, the connection whose box is open.
  await $('check').onclick();
  const shown = $('verify-status').children[0].children[0].text;
  const selected = vm.runInContext('selectedClient', ctx);
  console.log(JSON.stringify({ opened, pinned, shown, selected }));
  process.exit(opened === 'READ_THIS_ROUND_B' && pinned === 'B'
    && shown === 'READ_THIS_ROUND_B' && selected === 'B' ? 0 : 1);
})().catch(error => {
  console.log(JSON.stringify({ error: String(error && error.message) }));
  process.exit(1);
});
"""


def test_previewing_another_ai_keeps_the_open_verification_target(tmp_path):
    """Bug: a preview of an unconfirmed connection stole the check target.

    Opening B's verification area, previewing A and then editing the add form
    left B on screen but A's unconfirmed preview id inside, and the single-active
    fallback hid that loss. A preview is not a connection: it must never become
    the target.
    """
    node = shutil.which('node')
    if not node:
        pytest.skip('node is not installed; the source check above still applies')
    harness = tmp_path / 'preview_target_harness.cjs'
    harness.write_text(PREVIEW_TARGET_HARNESS, encoding='utf-8')
    try:
        done = subprocess.run([node, str(harness)], cwd=str(ROOT),
                              capture_output=True, text=True, timeout=120)
    except OSError as error:
        pytest.skip(f'node cannot be started here: {error}')
    assert done.returncode == 0, done.stdout + done.stderr
    assert '"pinned":"B"' in done.stdout.replace(' ', '')


def test_the_preview_handler_never_targets_the_unconfirmed_connection():
    """Cheap guard: only the server's apply answer may point the box at a new id."""
    source = (ROOT / 'pac' / 'static' / 'app.js').read_text(encoding='utf-8')
    handler = source.split("$('connect-preview').onclick", 1)[1].split(
        'function invalidatePreview()', 1)[0]
    assert 'preview.client_id' not in handler, \
        'a preview names no connection yet, so it cannot be the check target'


def test_render_clients_drops_a_target_that_is_no_longer_active():
    """Revoking elsewhere must not leave the check aimed at a gone connection."""
    source = (ROOT / 'pac' / 'static' / 'app.js').read_text(encoding='utf-8')
    body = source.split('function renderClients()', 1)[1].split(
        "$('connect-preview').onclick", 1)[0]
    assert 'active.some(c => c.id === selectedClient)' in body
    assert "selectedClient = null" in body
    assert "$('verify-step').hidden = true" in body


STALE_TARGET_HARNESS = r"""
const vm = require('node:vm');
const fs = require('node:fs');
const app = fs.readFileSync('pac/static/app.js', 'utf8');
const elements = new Map();
const $ = id => {
  if (!elements.has(id)) elements.set(id, {
    scrollIntoView() {}, children: [], hidden: false, textContent: '', value: '',
    options: [], selectedOptions: [], disabled: false,
  });
  return elements.get(id);
};
const el = (tag, text, parent) => {
  const node = { tag, text, children: [], className: '', onclick: null };
  if (parent) (parent.children ??= []).push(node);
  return node;
};
const clear = node => (node.children = [], node);
const ver = (state, label) => ({ state, label, detail: 'detail', stuck_at: 'step', hints: [] });
const a = { id: 'A', name: 'codex', project: null, revoked: 0,
            verification: ver('read_this_round', 'READ_THIS_ROUND_A'),
            last_read_at: null, last_saved_at: null, review: null };
const b = { id: 'B', name: 'claude-code', project: null, revoked: 0,
            verification: ver('config_written', 'CONFIG_WRITTEN_B'),
            last_read_at: null, last_saved_at: null, review: null };
const ctx = {
  $, clear, el, state: { clients: [a, b] }, run: f => f(), tell() {},
  absolute: () => '—', confirmAction: async () => false,
};
vm.createContext(ctx);
const slice = (from, to) => app.slice(app.indexOf(from), app.indexOf(to));
vm.runInContext(
  'const clientName = { codex: "Codex", "claude-code": "Claude Code" };'
  + slice('function verificationTone', "$('connect-preview').onclick")
  + 'let preview = null; let selectedClient = "A";', ctx);
vm.runInContext('showVerification(state.clients[0]);', ctx);
const opened = $('verify-step').hidden;
// A is revoked from another page; refresh rebuilds the card list without A.
vm.runInContext('state.clients = [Object.assign({}, state.clients[0], { revoked: 1 }), state.clients[1]]; renderClients();', ctx);
const selected = vm.runInContext('selectedClient', ctx);
const hidden = $('verify-step').hidden;
console.log(JSON.stringify({ opened, selected, hidden }));
process.exit(opened === false && selected === null && hidden === true ? 0 : 1);
"""


def test_a_refresh_drops_the_verification_target_after_a_remote_revoke(tmp_path):
    """Bug: revoking on “AI 读取” left the connection page aimed at a gone id.

    The card list refreshes on every state pull. If the open verification target
    is no longer an active connection, the box must close and the next check
    must ask the owner to pick again (or use the sole remaining connection) -
    not keep answering for a connection that can no longer read anything.
    """
    node = shutil.which('node')
    if not node:
        pytest.skip('node is not installed; the source check above still applies')
    harness = tmp_path / 'stale_target_harness.cjs'
    harness.write_text(STALE_TARGET_HARNESS, encoding='utf-8')
    try:
        done = subprocess.run([node, str(harness)], cwd=str(ROOT),
                              capture_output=True, text=True, timeout=120)
    except OSError as error:
        pytest.skip(f'node cannot be started here: {error}')
    assert done.returncode == 0, done.stdout + done.stderr
    assert '"selected":null' in done.stdout.replace(' ', '')


MISSING_TARGET_HARNESS = r"""
const vm = require('node:vm');
const fs = require('node:fs');
const app = fs.readFileSync('pac/static/app.js', 'utf8');
const elements = new Map();
const $ = id => {
  if (!elements.has(id)) elements.set(id, {
    scrollIntoView() {}, children: [], hidden: false, textContent: '', value: '',
  });
  return elements.get(id);
};
const el = (tag, text, parent) => { const node = { tag, text, children: [] }; (parent.children ??= []).push(node); return node; };
const clear = node => (node.children = [], node);
const ver = (state, label) => ({ state, label, detail: 'detail', stuck_at: 'step', hints: [] });
const b = { id: 'B', name: 'claude-code', project: null, revoked: 0,
            verification: ver('read_this_round', 'READ_THIS_ROUND_B') };
const ctx = {
  $, clear, el, state: { clients: [b] }, run: f => f(), tell() {},
  refresh: async () => {},
  act: async () => { throw Error('check must not call an action'); },
};
vm.createContext(ctx);
const slice = (from, to) => app.slice(app.indexOf(from), app.indexOf(to));
vm.runInContext(slice('function verificationTone', 'function renderClients')
  + 'let preview = null; let selectedClient = "A";', ctx);
vm.runInContext(slice("$('check').onclick", "$('config-restore').onclick"), ctx);
$('check').onclick().then(() => {
  console.log(JSON.stringify({ gone: false, selected: null }));
  process.exit(1);
}, error => {
  const message = String(error && error.message);
  const selected = vm.runInContext('selectedClient', ctx);
  // Keep the process stdout ASCII-only: Windows consoles may not decode the
  // Chinese error text, and the return code already carries the assertion.
  const gone = message.includes('\u8fd9\u4e2a\u8fde\u63a5\u5df2\u7ecf\u4e0d\u5728\u4e86');
  console.log(JSON.stringify({ gone, selected }));
  process.exit(gone && selected === 'A' ? 0 : 1);
});
"""


def test_check_refuses_a_missing_pinned_connection_instead_of_another(tmp_path):
    """Bug: a gone pinned id used to fall through to the sole remaining connection.

    When the owner started the check on A, presenting B's read as the answer
    would be the wrong-client bug again. The handler must say A is gone.
    """
    node = shutil.which('node')
    if not node:
        pytest.skip('node is not installed; the source check above still applies')
    harness = tmp_path / 'missing_target_harness.cjs'
    harness.write_text(MISSING_TARGET_HARNESS, encoding='utf-8')
    try:
        done = subprocess.run([node, str(harness)], cwd=str(ROOT),
                              capture_output=True, text=True, encoding='utf-8',
                              timeout=120)
    except OSError as error:
        pytest.skip(f'node cannot be started here: {error}')
    assert done.returncode == 0, (done.stdout or '') + (done.stderr or '')
    assert '"gone":true' in (done.stdout or '').replace(' ', '')


def test_a_failed_round_record_still_returns_the_write(round_client, round_root, monkeypatch):
    """Bug: mark_config_written failure after a real write hid backup_id and status.

    The config and credential are already on disk. A 500 left the owner unable to
    restore from the page and showed "还未读 / 配置是否已经写入" for a file that
    was already swapped. The response must keep the write's ids and a usable
    配置已写入 verification; the connection must stay active.
    """
    headers = login(round_client)
    preview = preview_connection(round_client, headers)
    real_mark = Store.mark_config_written
    calls = {'n': 0}

    def always_fail(self, *args, **kwargs):
        calls['n'] += 1
        raise sqlite3.OperationalError('synthetic lock')

    monkeypatch.setattr(Store, 'mark_config_written', always_fail)
    applied = round_client.post('/api/action/connect-apply',
                                json={'preview_id': preview['preview_id']},
                                headers=headers)
    assert applied.status_code == 200, applied.text
    body = applied.json()
    assert calls['n'] == 2, 'a transient failure gets one retry before giving up'
    assert body['client_id'] == preview['client_id']
    assert body['backup_id']
    assert body['written_at']
    assert body['round_record_failed'] is True
    assert body['verification']['state'] == 'config_written'
    assert body['verification']['label'] == '配置已写入'
    assert body['verification']['target'] == body['target']
    refreshed = verification_of(round_client, preview['client_id'])
    assert refreshed['state'] == 'config_written'
    assert refreshed['label'] == '配置已写入'
    assert Path(body['target']).is_file()
    assert (round_root / 'credentials' / (preview['client_id'] + '.key')).is_file()
    # Connection stays; re-preview is blocked until revoke, same as a normal write.
    blocked = round_client.post('/api/action/connect-preview', json={
        'client': 'claude-code', 'can_write': True,
        'categories': ['profile.background'],
    }, headers=headers)
    assert blocked.status_code == 400
    assert '已连接' in blocked.json()['error']

    read_as_client(round_root, preview['client_id'])
    assert verification_of(round_client, preview['client_id'])['state'] == 'read_this_round'
    # Staging linked the backup before the swap so its ID alone closes the round.
    monkeypatch.setattr(Store, 'mark_config_written', real_mark)
    restored = round_client.post('/api/action/restore-config', json={
        'backup_id': body['backup_id'],
    }, headers=headers)
    assert restored.status_code == 200
    assert restored.json()['client_id'] == preview['client_id']
    assert restored.json()['verification']['state'] == 'round_closed'
    assert restored.json()['verification']['label'] == '本轮已结束'
    assert not Path(body['target']).exists()


@pytest.mark.parametrize('legacy_backup', [False, True])
def test_failed_record_rollback_uses_the_backup_owner(
        round_client, round_root, monkeypatch, legacy_backup):
    headers = login(round_client)
    b = preview_connection(round_client, headers, name='codex')
    written_b = apply_preview(round_client, headers, b['preview_id'])
    b_bytes = Path(written_b['target']).read_bytes()
    read_as_client(round_root, b['client_id'])
    assert verification_of(round_client, b['client_id'])['state'] == 'read_this_round'

    target_a = round_root / 'test-client-home' / '.claude.json'
    target_a.write_text('{"existing": true}\n', encoding='utf-8')
    original_a = target_a.read_bytes()
    a = preview_connection(round_client, headers)

    def unavailable(*args, **kwargs):
        raise sqlite3.OperationalError('synthetic lock')

    real_apply = connections.apply

    def apply_without_staging(root, preview, *, stage_round):
        return real_apply(root, preview)

    with monkeypatch.context() as patch:
        if legacy_backup:
            patch.setattr(connections, 'apply', apply_without_staging)
        patch.setattr(Store, 'mark_config_written', unavailable)
        written_a = apply_preview(round_client, headers, a['preview_id'])
    assert written_a['round_record_failed'] is True
    assert target_a.read_bytes() != original_a

    restored = round_client.post('/api/action/restore-config', json={
        'backup_id': written_a['backup_id'], 'client_id': b['client_id'],
    }, headers=headers)
    assert restored.status_code == 200, restored.text
    assert target_a.read_bytes() == original_a
    assert Path(written_b['target']).read_bytes() == b_bytes
    assert restored.json()['client_id'] == a['client_id']
    assert verification_of(round_client, a['client_id'])['state'] == 'round_closed'
    assert verification_of(round_client, b['client_id'])['state'] == 'read_this_round'


def test_the_apply_handler_keeps_write_ids_when_round_recording_fails():
    """Cheap guard: client_id is set before mark_config_written, not only after."""
    source = (ROOT / 'pac' / 'web.py').read_text(encoding='utf-8')
    apply = source.split("elif action == 'connect-apply':", 1)[1].split(
        "elif action == 'restore-config':", 1)[0]
    named = apply.index("result['client_id'] = connection['id']")
    marked = apply.index('store.mark_config_written(')
    assert named < marked, 'the write ids must be on the response before recording'
    assert 'round_record_failed' in apply
    assert 'baseline_at=result[\'written_at\']' in apply or \
           'baseline_at=result["written_at"]' in apply


