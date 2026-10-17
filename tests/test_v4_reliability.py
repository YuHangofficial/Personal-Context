"""V4 phase 4 - reliability and safety for the capabilities this mission added.

V3 already covers the base guarantees (permissions, private-note isolation,
revocation, restarts, illegal requests). This file covers what V4 added or
changed: the review payload, the Settings review queue, and the real-client
harness itself - including that arm A of the A/B test genuinely has no access.

Assertions are written to fail on real breakage. Two of the tests below exist
specifically because earlier suites passed while the feature was broken.
"""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

from pac.context import ContextService
from pac.profile import Store
from pac.store import Denied

ROOT = Path(__file__).resolve().parents[1]

import tools.real_client as rc  # noqa: E402


# --------------------------------------------------------------------------- #
# The review payload
# --------------------------------------------------------------------------- #

@pytest.fixture
def world(tmp_path):
    root = tmp_path / 'data'
    store = Store(root)
    context = ContextService(store)
    context.create('我是一名计算机专业本科生', category='profile.background', title='我的背景')
    context.create('我希望从事 AI Infrastructure 工作', category='profile.occupation',
                   title='工作方向')
    credential = store.connect_user('claude-code', can_write=True,
                                    categories=['profile.background', 'profile.occupation'])
    return {'root': root, 'store': store, 'context': context, 'credential': credential}


def propose(world, entries, key='t1'):
    from pac.service import Service
    return Service(world['root']).call(world['credential']['token'],
                                       'context_record_observations',
                                       {'entries': entries, 'idempotency_key': key})


def test_a_conflicting_proposal_reports_the_value_it_would_replace(world):
    propose(world, [{'fact_key': 'profile.occupation',
                     'content': '用户希望从事数据分析工作',
                     'evidence': '用户在对话中提到数据清洗'}])
    batch = world['store'].pending()[0]
    entry = batch['entries'][0]
    assert entry['content'] == '用户希望从事数据分析工作'
    assert entry['replaces']['content'] == '我希望从事 AI Infrastructure 工作'
    assert entry['replaces']['version'] == 1
    assert batch['actor_name'] == 'claude-code'


def test_adding_a_new_fact_needs_approval_and_is_labelled_as_unconfirmed(tmp_path):
    """V5 inverted this expectation. It used to assert that an AI could add a fact
    to an empty category without asking, which was the behaviour V4 shipped. The
    mission puts every AI-originated write behind the owner's approval, so the
    same scenario now waits - and once approved, is still labelled as AI-written
    rather than confirmed by the user.
    """
    root = tmp_path / 'data'
    store = Store(root)
    context = ContextService(store)
    context.create('我是一名计算机专业本科生', category='profile.background', title='背景')
    credential = store.connect_user('claude-code', can_write=True,
                                    categories=['profile.background', 'profile.goals'])
    from pac.service import Service
    result = Service(root).call(credential['token'], 'context_record_observations',
                                {'entries': [{'fact_key': 'profile.goals',
                                              'content': '用户正在学习分布式系统',
                                              'evidence': '用户在对话中提到'}],
                                 'idempotency_key': 'fresh'})
    assert result['status'] == 'pending', 'V5: an addition must wait for the owner'
    assert [e for e in context.list_entries(limit=50)['items']
            if e['fact_key'] == 'profile.goals'] == [], 'it must not be applied yet'

    batch = store.pending()[0]
    store.review(batch['id'], batch['current_revision'], True)
    entry = next(e for e in context.list_entries(limit=50)['items']
                 if e['fact_key'] == 'profile.goals')
    assert entry['content'] == '用户正在学习分布式系统'
    assert entry['author'] == 'claude-code', 'the AI that proposed it is still recorded'
    assert entry['trust'] == '你确认过', \
        'after approval it is confirmed - by the owner, which is the whole point'
    assert entry['origin_kind'] == 'agent', \
        'it stays AI-originated rather than being relabelled as manual'


def test_an_inferred_addition_does_need_approval(tmp_path):
    """The same addition, but marked as a guess, is held instead."""
    root = tmp_path / 'data'
    store = Store(root)
    context = ContextService(store)
    context.create('我是一名计算机专业本科生', category='profile.background', title='背景')
    credential = store.connect_user('claude-code', can_write=True,
                                    categories=['profile.background', 'profile.goals'])
    from pac.service import Service
    result = Service(root).call(
        credential['token'], 'context_record_observations',
        {'entries': [{'fact_key': 'profile.goals', 'content': '用户正在学习分布式系统',
                      'evidence': 'AI 推测', 'inferred': True}],
         'idempotency_key': 'guess'})
    assert result['status'] == 'pending'
    assert result['reason']
    assert not any(e['fact_key'] == 'profile.goals'
                   for e in context.list_entries(limit=50)['items'])


def test_the_actor_name_survives_a_revoked_client(world):
    propose(world, [{'fact_key': 'profile.occupation', 'content': 'x', 'evidence': 'e'}])
    world['store'].revoke(world['credential']['id'])
    batch = world['store'].pending()[0]
    # The client row still exists, so the name is still resolvable.
    assert batch['actor_name'] == 'claude-code'


def test_replaces_is_json_serialisable(world):
    """The web layer has to put this on the wire."""
    propose(world, [{'fact_key': 'profile.occupation', 'content': 'y', 'evidence': 'e'}])
    payload = json.loads(json.dumps(world['store'].pending(), ensure_ascii=False))
    assert payload[0]['entries'][0]['replaces']['content'].startswith('我希望从事')


# --------------------------------------------------------------------------- #
# The Settings review queue
# --------------------------------------------------------------------------- #

def test_state_endpoint_carries_the_review_payload(world):
    propose(world, [{'fact_key': 'profile.occupation', 'content': '用户希望从事数据分析',
                     'evidence': '依据文本'}])
    from fastapi.testclient import TestClient
    from pac.web import create_app
    client = TestClient(create_app(world['root'], 'v4-secret', test_mode=True),
                        base_url='http://127.0.0.1:8798')
    headers = {'Origin': 'http://127.0.0.1:8798'}
    headers['X-CSRF-Token'] = client.post(
        '/api/login', json={'secret': 'v4-secret'}, headers=headers).json()['csrf']
    state = client.get('/api/state', headers=headers).json()
    assert state['pending'], 'the review queue must reach the page'
    batch = state['pending'][0]
    assert batch['actor_name'] == 'claude-code'
    entry = batch['entries'][0]
    assert entry['replaces']['content'] == '我希望从事 AI Infrastructure 工作'
    assert entry['evidence'] == '依据文本'


def test_the_settings_page_renders_the_queue_on_a_fresh_load():
    """Regression: renderPending() ran only from refresh(), so a freshly opened
    Settings page showed an empty queue while proposals were waiting. The browser
    test in test_v4_review_closure.py caught it; this pins the cause."""
    source = (ROOT / 'pac' / 'static' / 'app.js').read_text(encoding='utf-8')
    settings = source.split('async function renderSettings()', 1)[1].split('\n}', 1)[0]
    assert 'renderPending()' in settings, \
        'the settings page must paint the review queue when it is opened'


# --------------------------------------------------------------------------- #
# The real-client harness
# --------------------------------------------------------------------------- #

def test_arm_a_of_the_comparison_has_no_server_at_all(tmp_path):
    """The control arm must not be able to read anything."""
    from tools.ab_comparison import empty_config
    config = json.loads(empty_config(tmp_path).read_text(encoding='utf-8'))
    assert config['mcpServers'] == {}, 'the control arm was given a server'


def test_the_generated_mcp_config_points_only_at_synthetic_data(tmp_path):
    world = rc.build_world(tmp_path / 'data')
    config_path = rc.write_mcp_config(tmp_path, world)
    config = json.loads(config_path.read_text(encoding='utf-8'))
    server = config['mcpServers']['personal-context']
    joined = ' '.join([server['command'], *server['args']])
    assert str(world['root']) in joined
    assert '--data-dir' in server['args']
    # It must not point at any other build's data.
    for forbidden in ('PersonalAIContextPreview-OvernightV2', 'PersonalAIContextPreview-V3'):
        assert forbidden not in ' '.join(server['args']), forbidden
    key = Path(server['args'][server['args'].index('--key-file') + 1])
    assert key.read_text(encoding='utf-8') == world['credential']['token']


def test_the_real_call_uses_a_budget_cap_and_strict_mcp(tmp_path):
    """Pins the two flags that keep a paid call bounded and isolated."""
    source = (ROOT / 'tools' / 'real_client.py').read_text(encoding='utf-8')
    for flag in ("'--strict-mcp-config'", "'--max-budget-usd'",
                 "'--no-session-persistence'", "'--allowedTools'"):
        assert flag in source, f'{flag} missing - a safety property was dropped'


def test_the_synthetic_user_matches_the_brief(tmp_path):
    world = rc.build_world(tmp_path / 'data')
    entries = world['context'].list_entries(limit=100)['items']
    facts = {e['fact_key']: e['content'] for e in entries if e['fact_key']}
    assert facts['profile.background'] == '我是一名计算机专业本科生'
    assert facts['profile.goals'] == '我正在学习操作系统和 Rust'
    assert facts['profile.occupation'] == '我希望从事 AI Infrastructure 工作'
    assert facts['profile.response_detail'] == '我喜欢带代码实例的技术解释'
    private = [e for e in entries if e['title'] == '私人笔记']
    assert private and rc.PRIVATE_MARKER in private[0]['content']
    policy = world['store'].clients()[0]
    assert policy['name'] == 'claude-code'


def test_the_scorer_detects_a_leak_and_a_fabrication():
    """The checks must actually fire, or the comparison proves nothing."""
    from tools.ab_comparison import score
    spec = {'needs': ['操作系统', 'Rust']}
    clean = score('你会用到操作系统和 Rust。', spec, [])
    assert clean['cited_expected_count'] == 2
    assert not clean['leaked_forbidden'] and not clean['fabricated_background']

    dirty = score(f'作为产品经理，你在大厂工作多年。{rc.PRIVATE_MARKER} 还有科幻小说。',
                  spec, [])
    assert dirty['leaked_forbidden'], 'the leak check did not fire'
    assert dirty['fabricated_background'], 'the fabrication check did not fire'
    assert dirty['cited_expected_count'] == 0


def test_mcp_call_helper_refuses_a_bad_tool(tmp_path):
    """The helper used by the browser tests must report failure, not fake success."""
    world = rc.build_world(tmp_path / 'data')
    completed = subprocess.run(
        [sys.executable, str(ROOT / 'tools' / 'mcp_call.py'),
         '--data-dir', str(world['root']),
         '--token', world['credential']['token'],
         '--tool', 'context_delete_everything'],
        capture_output=True, text=True, encoding='utf-8', errors='replace',
        timeout=120, cwd=str(ROOT))
    assert completed.returncode != 0, 'a non-existent tool was reported as success'
    assert 'error' in completed.stdout.lower()


def test_mcp_call_helper_reads_only_the_granted_categories(tmp_path):
    world = rc.build_world(tmp_path / 'data')
    completed = subprocess.run(
        [sys.executable, str(ROOT / 'tools' / 'mcp_call.py'),
         '--data-dir', str(world['root']),
         '--token', world['credential']['token'],
         '--tool', 'context_get_profile'],
        capture_output=True, text=True, encoding='utf-8', errors='replace',
        timeout=120, cwd=str(ROOT))
    assert completed.returncode == 0, completed.stdout + completed.stderr
    payload = json.loads(completed.stdout)
    keys = {item['fact_key'] for item in payload['items']}
    assert keys == set(rc.GRANTED), keys
    assert rc.PRIVATE_MARKER not in completed.stdout
    assert '科幻小说' not in completed.stdout


def test_revoking_stops_the_mcp_helper_immediately(tmp_path):
    world = rc.build_world(tmp_path / 'data')
    world['store'].revoke(world['credential']['id'])
    completed = subprocess.run(
        [sys.executable, str(ROOT / 'tools' / 'mcp_call.py'),
         '--data-dir', str(world['root']),
         '--token', world['credential']['token'],
         '--tool', 'context_get_profile'],
        capture_output=True, text=True, encoding='utf-8', errors='replace',
        timeout=120, cwd=str(ROOT))
    assert completed.returncode != 0, 'a revoked credential still read the profile'
    assert rc.PRIVATE_MARKER not in completed.stdout
    assert '计算机专业本科生' not in completed.stdout


def test_duplicate_proposals_do_not_multiply_rows(tmp_path):
    """The same idempotency key twice must be a retry, not a second proposal."""
    world = rc.build_world(tmp_path / 'data')
    from pac.service import Service
    service = Service(world['root'])
    arguments = {'entries': [{'fact_key': 'profile.goals', 'content': '重复提交',
                              'evidence': 'e'}], 'idempotency_key': 'same'}
    first = service.call(world['credential']['token'], 'context_record_observations', arguments)
    second = service.call(world['credential']['token'], 'context_record_observations', arguments)
    assert first == second, 'a retry must return the first result'
    assert len(world['store'].pending()) == 1


def test_a_restart_preserves_the_review_queue(tmp_path):
    world = rc.build_world(tmp_path / 'data')
    from pac.service import Service
    Service(world['root']).call(
        world['credential']['token'], 'context_record_observations',
        {'entries': [{'fact_key': 'profile.goals', 'content': '重启前的建议',
                      'evidence': 'e'}], 'idempotency_key': 'restart'})
    reopened = Store(tmp_path / 'data')
    pending = reopened.pending()
    assert len(pending) == 1
    assert pending[0]['entries'][0]['content'] == '重启前的建议'
    assert pending[0]['entries'][0]['replaces']['content'] == '我正在学习操作系统和 Rust'
