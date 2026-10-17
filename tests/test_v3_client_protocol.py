"""V3 core test 2 - MCP protocol and real-client compatibility.

Three levels of evidence, kept strictly apart:

  PROTOCOL PASS  a real MCP client library completes the handshake with our real
                 server subprocess over stdio and gets valid protocol responses
  CLIENT PASS    the real Claude Code binary reads the config our product
                 generates, launches our server, and reports it Connected
  BLOCKED        having Claude Code actually *use* the context in a conversation,
                 which needs a model call and is therefore out of bounds

Nothing here claims a model consumed the context. That step is recorded BLOCKED.
"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest

from pac.context import ContextService
from pac.profile import Store
from tests.v3_support import (GRANTED, PRIVATE_NOTE_MARKER, ROOT, SYNTHETIC_FACTS,
                              build_synthetic_user, connect_test_ai, fingerprint,
                              profile_items, real_user_config_paths)

CLAUDE = shutil.which('claude')


# --------------------------------------------------------------------------- #
# What is installed
# --------------------------------------------------------------------------- #

def test_installed_clients_are_detected():
    """Records what is available, so CLIENT-level claims can be checked."""
    report = {'claude': CLAUDE, 'codex': shutil.which('codex'),
              'node': shutil.which('node'), 'python': sys.executable}
    assert report['python']
    print('\ninstalled clients:', json.dumps(report, ensure_ascii=False))
    if not CLAUDE:
        pytest.skip('Claude Code is not installed; CLIENT-level tests are BLOCKED')
    version = subprocess.run([CLAUDE, '--version'], capture_output=True, text=True, encoding='utf-8', errors='replace',
                             timeout=60).stdout.strip()
    assert 'Claude Code' in version, version
    print('claude version:', version)


# --------------------------------------------------------------------------- #
# PROTOCOL: a real MCP client against a real server subprocess
# --------------------------------------------------------------------------- #

@pytest.fixture
def server(tmp_path):
    """A real stdio MCP server for one synthetic user, with a granted principal."""
    root = tmp_path / 'data'
    store = Store(root)
    context = ContextService(store)
    build_synthetic_user(store, context)
    credential = connect_test_ai(store)
    from tests.v3_support import McpClient
    client = McpClient(root, credential['token'], tmp_path / 'cred.key')
    return {'root': root, 'store': store, 'context': context,
            'credential': credential, 'client': client}


def test_protocol_handshake_and_tool_list(server):
    """PROTOCOL: initialize succeeds and the advertised tools are the real ones."""
    tools = server['client'].tools()
    # V5 added context_request_removal: an AI could previously only propose a
    # replacement, never ask for a stale memory to be taken away.
    # V7 added decision_claim_packet: claim one owner-released decision packet.
    assert len(tools) == 14, tools
    assert set(tools) == {
        'context_get_capabilities', 'context_get_profile', 'context_record_observations',
        'context_request_removal', 'context_submit_memory_reports',
        'context_get_update_status',
        'context_acknowledge_review', 'bus_list_sources',
        'bus_search', 'bus_get_item', 'bus_get_thread', 'bus_get_bundle',
        'bus_get_changes', 'decision_claim_packet'}


def test_protocol_read_returns_the_granted_categories(server):
    """PROTOCOL: a read over the wire returns exactly the granted facts."""
    items, payload = profile_items(server['client'].call('context_get_profile'))
    assert {item['fact_key'] for item in items} == set(GRANTED)
    assert payload['read_mode'] == 'local_profile'
    body = json.dumps(payload, ensure_ascii=False)
    assert PRIVATE_NOTE_MARKER not in body
    assert '科幻小说' not in body


def test_protocol_write_reaches_the_pending_queue(server):
    """PROTOCOL: a proposal over the wire lands in the owner's review queue."""
    server['client'].call('context_record_observations',
                          entries=[{'fact_key': 'profile.goals',
                                    'content': '用户正在学习分布式系统。',
                                    'evidence': '协议测试'}],
                          idempotency_key='proto-1')
    pending = server['store'].pending()
    assert len(pending) == 1
    assert pending[0]['entries'][0]['content'] == '用户正在学习分布式系统。'


def test_protocol_rejects_an_unknown_tool(server):
    """PROTOCOL: calling a tool that does not exist is an error, not a silent pass."""
    with pytest.raises(Exception):
        server['client'].call('context_delete_everything')


def test_protocol_rejects_a_bad_argument_type(server):
    """PROTOCOL: a wrongly typed argument is refused by the server."""
    with pytest.raises(Exception):
        server['client'].call('context_get_profile', max_chars='not-a-number')


def test_protocol_survives_a_revoked_credential(tmp_path):
    """PROTOCOL: after revocation the server still starts and answers with a refusal,
    rather than crashing or leaking."""
    root = tmp_path / 'data'
    store = Store(root)
    context = ContextService(store)
    build_synthetic_user(store, context)
    credential = connect_test_ai(store)
    from tests.v3_support import McpClient
    client = McpClient(root, credential['token'], tmp_path / 'cred.key')
    assert profile_items(client.call('context_get_profile'))[0]

    store.revoke(credential['id'])
    with pytest.raises(Exception):
        client.call('context_get_profile')
    # The data is still there for the owner.
    assert len(context.list_entries()['items']) > 0


def test_protocol_survives_a_garbage_credential_file(tmp_path):
    """PROTOCOL: a nonsense credential must not crash the server into a hang."""
    root = tmp_path / 'data'
    store = Store(root)
    context = ContextService(store)
    build_synthetic_user(store, context)
    from tests.v3_support import McpClient
    client = McpClient(root, 'not-a-real-token', tmp_path / 'cred.key')
    with pytest.raises(Exception):
        client.call('context_get_profile')


def test_protocol_reconnects_and_sees_persisted_data(tmp_path):
    """PROTOCOL: a second connection to the same data directory sees the same rows."""
    root = tmp_path / 'data'
    store = Store(root)
    context = ContextService(store)
    build_synthetic_user(store, context)
    credential = connect_test_ai(store)
    from tests.v3_support import McpClient
    key = tmp_path / 'cred.key'
    first = McpClient(root, credential['token'], key)
    before, _ = profile_items(first.call('context_get_profile'))

    second = McpClient(root, credential['token'], key)
    after, _ = profile_items(second.call('context_get_profile'))
    assert sorted((i['id'], i['version']) for i in before) == \
        sorted((i['id'], i['version']) for i in after)


def test_a_client_error_does_not_kill_the_service(tmp_path):
    """An agent cannot take the service down for other clients."""
    root = tmp_path / 'data'
    store = Store(root)
    context = ContextService(store)
    build_synthetic_user(store, context)
    credential = connect_test_ai(store)
    from tests.v3_support import InProcessClient, McpClient
    client = McpClient(root, credential['token'], tmp_path / 'cred.key')

    for bad in ({'entries': 'nope', 'idempotency_key': 'x'},
                {'entries': [{'content': 'x'}], 'idempotency_key': 'y'},
                {'entries': [{'content': 'x' * 99999, 'evidence': 'e'}],
                 'idempotency_key': 'z'}):
        with pytest.raises(Exception):
            client.call('context_record_observations', **bad)

    # A fresh in-process call on the same data still works.
    other = InProcessClient(root, credential['token'])
    assert profile_items(other.call('context_get_profile'))[0]


def test_the_server_exits_non_zero_on_a_revoked_credential(tmp_path):
    """Pins the fail-fast behaviour that makes a client report the server as failed.

    Before this, the handshake succeeded with a revoked credential and every tool
    call failed afterwards, so `claude mcp list` said Connected while nothing worked.
    """
    root = tmp_path / 'data'
    store = Store(root)
    context = ContextService(store)
    build_synthetic_user(store, context)
    credential = connect_test_ai(store)
    key = tmp_path / 'cred.key'
    key.write_text(credential['token'], encoding='utf-8')

    healthy = subprocess.run(
        [sys.executable, str(ROOT / 'main.py'), '--data-dir', str(root), 'mcp',
         '--key-file', str(key)],
        input='', capture_output=True, text=True, encoding='utf-8',
        errors='replace', timeout=90)
    assert 'invalid-or-revoked-credential' not in (healthy.stderr + healthy.stdout)

    store.revoke(credential['id'])
    revoked = subprocess.run(
        [sys.executable, str(ROOT / 'main.py'), '--data-dir', str(root), 'mcp',
         '--key-file', str(key)],
        input='', capture_output=True, text=True, encoding='utf-8',
        errors='replace', timeout=90)
    assert revoked.returncode != 0, 'a revoked credential was served'
    assert 'invalid-or-revoked-credential' in (revoked.stderr + revoked.stdout)
    # It must refuse without writing anything or printing any user content.
    assert PRIVATE_NOTE_MARKER not in (revoked.stderr + revoked.stdout)


@pytest.mark.parametrize('content', ['not-a-real-token', '', '   ', 'pcp_' + 'x' * 43])
def test_the_server_exits_non_zero_on_a_bad_credential(tmp_path, content):
    root = tmp_path / 'data'
    store = Store(root)
    build_synthetic_user(store, ContextService(store))
    key = tmp_path / 'cred.key'
    key.write_text(content, encoding='utf-8')
    result = subprocess.run(
        [sys.executable, str(ROOT / 'main.py'), '--data-dir', str(root), 'mcp',
         '--key-file', str(key)],
        input='', capture_output=True, text=True, encoding='utf-8',
        errors='replace', timeout=90)
    assert result.returncode != 0, f'{content!r} was served'


def test_the_server_exits_non_zero_when_the_key_file_is_missing(tmp_path):
    root = tmp_path / 'data'
    store = Store(root)
    build_synthetic_user(store, ContextService(store))
    result = subprocess.run(
        [sys.executable, str(ROOT / 'main.py'), '--data-dir', str(root), 'mcp',
         '--key-file', str(tmp_path / 'absent.key')],
        input='', capture_output=True, text=True, encoding='utf-8',
        errors='replace', timeout=90)
    assert result.returncode != 0
    assert 'invalid-or-revoked-credential' in (result.stderr + result.stdout)


def test_no_mcp_server_process_is_left_running():
    """After the tests above, this build must have left no MCP server behind.

    The search is scoped to processes naming THIS repository. A wider match on
    'main.py mcp' also catches servers belonging to other installations - the
    published preview the user has configured in their own client, for instance -
    which are not orphans and must not be reported as failures or killed.
    """
    import time
    time.sleep(1.5)
    listing = subprocess.run(
        ['powershell', '-NoProfile', '-Command',
         "Get-CimInstance Win32_Process -Filter \"Name='python.exe'\" | "
         "Where-Object { $_.CommandLine -like '*main.py*mcp*' } | "
         "Select-Object -ExpandProperty CommandLine"],
        capture_output=True, text=True, encoding='utf-8', errors='replace',
        timeout=90)
    mine = [line for line in listing.stdout.splitlines()
            if str(ROOT).lower() in line.lower()]
    assert not mine, f'this build left MCP servers running:\n' + '\n'.join(mine)


# --------------------------------------------------------------------------- #
# CLIENT: the real Claude Code binary
# --------------------------------------------------------------------------- #

@pytest.mark.skipif(CLAUDE is None, reason='Claude Code not installed - CLIENT level BLOCKED')
def test_real_claude_code_connects_to_our_server(tmp_path):
    """CLIENT PASS: the real binary accepts the config our product writes, launches
    our MCP server and completes the handshake.

    No model is invoked, so no billable call is made. Everything happens under an
    isolated CLAUDE_CONFIG_DIR; the user's own ~/.claude.json is fingerprinted
    before and after and must be byte-identical.
    """
    from pac import connections

    home = tmp_path / 'claude-config'
    data = tmp_path / 'data'
    home.mkdir()
    store = Store(data)
    context = ContextService(store)
    build_synthetic_user(store, context)
    credential = connect_test_ai(store, name='claude-code')
    key = data / 'credentials' / (credential['id'] + '.key')
    key.parent.mkdir(parents=True, exist_ok=True)
    key.write_text(credential['token'], encoding='utf-8')

    # The REAL profile, not the redirected one: conftest points USERPROFILE at a
    # scratch directory, so reading it here would compare two absent files and
    # assert nothing. When launched by the client probe this one really exists.
    watched = real_user_config_paths()
    before = fingerprint(watched)
    # Without this the comparison could be None == None and prove nothing, which
    # is exactly how this guard was vacuous before: it read USERPROFILE after
    # conftest had already redirected it at an empty scratch directory.
    if not any(value for value in before.values()):
        pytest.skip('no real client config on this machine to compare against')

    plan = connections.plan(data, 'claude-code', None, credential['id'],
                            user_level=True, home=home)
    connections.apply(data, plan)
    assert Path(plan['target']) == home / '.claude.json'

    environment = {**os.environ, 'CLAUDE_CONFIG_DIR': str(home),
                   'PAC_DATA_DIR': str(data)}
    listing = subprocess.run([CLAUDE, 'mcp', 'list'], capture_output=True, text=True, encoding='utf-8', errors='replace',
                             timeout=180, env=environment)
    output = listing.stdout + listing.stderr
    assert 'personal-context' in output, output
    assert 'Connected' in output, f'the real client did not connect:\n{output}'
    assert '✗' not in output and 'Failed' not in output, output

    after = fingerprint(watched)
    changed = [key for key in before if before[key] != after.get(key)]
    assert not changed, f'a CLIENT-level test modified the real config: {changed}'
    # The isolated config is where our entry must have gone.
    assert 'personal-context' in (home / '.claude.json').read_text(encoding='utf-8')


@pytest.mark.skipif(CLAUDE is None, reason='Claude Code not installed')
def test_real_client_health_check_fails_closed_on_a_bad_credential(tmp_path):
    """CLIENT PASS (negative): with a revoked credential the real client must not
    report a healthy connection."""
    from pac import connections

    home = tmp_path / 'claude-config'
    data = tmp_path / 'data'
    home.mkdir()
    store = Store(data)
    context = ContextService(store)
    build_synthetic_user(store, context)
    credential = connect_test_ai(store, name='claude-code')
    key = data / 'credentials' / (credential['id'] + '.key')
    key.parent.mkdir(parents=True, exist_ok=True)
    key.write_text('revoked-token-not-in-the-store', encoding='utf-8')

    plan = connections.plan(data, 'claude-code', None, credential['id'],
                            user_level=True, home=home)
    connections.apply(data, plan)

    environment = {**os.environ, 'CLAUDE_CONFIG_DIR': str(home),
                   'PAC_DATA_DIR': str(data)}
    listing = subprocess.run([CLAUDE, 'mcp', 'list'], capture_output=True, text=True, encoding='utf-8', errors='replace',
                             timeout=180, env=environment)
    output = listing.stdout + listing.stderr
    assert 'personal-context' in output, output
    assert 'Connected' not in output or '✗' in output or 'Failed' in output, \
        f'a bad credential reported a healthy connection:\n{output}'


# --------------------------------------------------------------------------- #
# BLOCKED, recorded rather than skipped silently
# --------------------------------------------------------------------------- #

def test_client_level_model_support_is_blocked_and_recorded():
    """The one step that would need a model call, recorded as BLOCKED.

    Having Claude Code actually read the context into a conversation requires a
    live model call on the user's account. The mission puts that out of bounds, so
    the gap is asserted explicitly rather than left as silence - and so that this
    file cannot be read as claiming more than it proves.
    """
    blockers = {
        'claude_code_model_reads_context': 'BLOCKED - needs a billable model call',
        'codex_cli_end_to_end': 'BLOCKED - Codex CLI is not installed',
        'live_platform_sync': 'BLOCKED - needs real GitHub/QQ/Feishu credentials',
    }
    assert all(value.startswith('BLOCKED') for value in blockers.values())
    for step, reason in blockers.items():
        print(f'{step}: {reason}')
