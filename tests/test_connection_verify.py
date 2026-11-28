"""First-connection verification: three plain states the owner can tell apart.

These tests assert the same Chinese labels and hints the connection page shows.
Nothing here inspects a credential or judges answer quality.
"""
import json
import shutil
import sqlite3
import subprocess
from datetime import datetime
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
    row = next(c for c in app_client.get('/api/state').json()['clients']
               if c['id'] == preview['client_id'])
    assert row['verification']['state'] == 'not_read'
    assert row['verification']['label'] == '还未读'
    assert row['verification']['config_written'] is False
    assert row['verification']['stuck_at'] == '卡在“配置是否已经写入”这一步。'


def test_old_read_before_rewrite_is_not_this_round(tmp_path):
    """An earlier read must not look like a successful test of a fresh write."""
    root = tmp_path / 'data'
    store = Store(root)
    connected = store.connect_user('codex')
    with store.db() as db:
        db.execute('UPDATE clients SET last_read_at=? WHERE id=?',
                   ('2026-01-01T00:00:00+00:00', connected['id']))
    home = root / 'home'
    home.mkdir()
    planned = connections.plan(root, 'codex', None, connected['id'], user_level=True, home=home)
    result = connections.apply(root, planned)
    store.mark_config_written(connected['id'], result['target'], result['backup_id'])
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
    # The round starts at the write itself, so the read cannot precede it.
    assert (datetime.fromisoformat(row['baseline_at'])
            <= datetime.fromisoformat(row['last_read_at']))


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
    assert body['verification']['state'] == 'not_read'
    assert body['verification']['config_written'] is False

    row = verification_of(round_client, preview['client_id'])
    assert row['state'] == 'not_read'
    assert row['label'] == '还未读'
    assert row['read_this_round'] is False
    assert row['config_written'] is False
    assert row['target'] is None
    assert connections.ROLLBACK_HINT in row['hints']
    assert row['stuck_at'] == '卡在“配置是否已经写入”这一步。'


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
    assert row['state'] == 'not_read'
    assert row['read_this_round'] is False
    assert row['config_written'] is False


def test_an_old_database_keeps_its_rows_and_gains_the_rollback_marker(tmp_path):
    """`CREATE TABLE IF NOT EXISTS` cannot add a column, so the older table is
    upgraded in place; no verification row is thrown away to get the flag."""
    root = tmp_path / 'data'
    store = Store(root)
    connected = store.connect_user('codex')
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
    assert connections.verification(row)['state'] == 'config_written'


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

