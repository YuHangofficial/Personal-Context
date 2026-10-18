"""Real stdio protocol test with synthetic data, NOT desktop/client UI proof."""
import asyncio
import json
from pathlib import Path
import sys
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from pac.profile import Store
from pac.decision import DecisionService
from tests.grants import FULL


def tool_payload(result):
    for block in result.content:
        text = getattr(block, 'text', None)
        if text:
            try:
                value = json.loads(text)
            except ValueError:
                continue
            if isinstance(value, dict):
                return value
    raise AssertionError('MCP tool returned no JSON object')


def test_two_stdio_principals(tmp_path):
    async def scenario():
        root = tmp_path/'data'
        store = Store(root)
        creds = [store.connect_user('codex', **FULL),store.connect_user('claude-code', **FULL)]
        for i, credential in enumerate(creds):
            key = tmp_path/f'key-{i}.key'
            key.write_text(credential['token'], encoding='utf-8')
            params = StdioServerParameters(command=sys.executable,args=[str(Path(__file__).resolve().parents[1]/'main.py'),'--data-dir',str(root),'mcp','--key-file',str(key)])
            async with stdio_client(params) as (read,write):
                async with ClientSession(read,write) as session:
                    await session.initialize()
                    names = {t.name for t in (await session.list_tools()).tools}
                    # V5 added context_request_removal, so an AI can ask for a stale memory
                    # to be removed instead of only being able to rewrite it.
                    assert len(names) == 14
                    assert {'context_record_observations', 'decision_claim_packet'} <= names
                    if i == 0:
                        saved = await session.call_tool('context_record_observations', {'idempotency_key':'transport','entries':[{'fact_key':'profile.skills','content':'Learning Python','evidence':'Synthetic user statement'}]})
                        assert not saved.is_error
                        # V5: an AI's write waits for the owner, so approve it here
                        # before expecting it to be readable back.
                        while store.pending():
                            batch = store.pending()[0]
                            store.review(batch['id'], batch['current_revision'], True)
                    readback = await session.call_tool('context_get_profile', {})
                    assert not readback.is_error
                    assert 'Learning Python' in str(readback)

    asyncio.run(asyncio.wait_for(scenario(), timeout=45))


def test_decision_packet_one_use_over_real_stdio(tmp_path):
    root = tmp_path / 'decision-data'
    store = Store(root)
    fact = store.save(None, 'profile', [{
        'fact_key': 'profile.skills', 'content': 'Synthetic decision skill',
        'evidence': 'Fictional owner confirmation',
    }], 'decision-mcp-fixture')['items'][0]
    target = store.connect_user('codex', **FULL)
    other = store.connect_user('claude-code', **FULL)
    decisions = DecisionService(store)
    decision = decisions.create('Synthetic choice of study subject')['id']
    items = [{'id': fact['id'], 'version': fact['version']}]
    preview = decisions.preview(decision, items, 'agent', target['id'])
    issued = decisions.release(decision, items, 'agent', preview['sha256'], target['id'])

    async def claim_as(credential, label, repeat=False):
        key = tmp_path / f'{label}.key'
        key.write_text(credential['token'], encoding='utf-8')
        params = StdioServerParameters(command=sys.executable, args=[
            str(Path(__file__).resolve().parents[1] / 'main.py'), '--data-dir', str(root),
            'mcp', '--key-file', str(key)])
        async with stdio_client(params) as (read, write):
            async with ClientSession(read, write) as session:
                await session.initialize()
                assert 'decision_claim_packet' in {
                    tool.name for tool in (await session.list_tools()).tools}
                result = await session.call_tool('decision_claim_packet', {
                    'share_id': issued['share_id']})
                if repeat:
                    second = await session.call_tool('decision_claim_packet', {
                        'share_id': issued['share_id']})
                    assert second.is_error
                    assert 'Synthetic decision skill' not in str(second.content)
                return result

    async def scenario():
        refused = await claim_as(other, 'other')
        assert refused.is_error
        assert 'Synthetic decision skill' not in str(refused.content)
        delivered = await claim_as(target, 'target', repeat=True)
        assert not delivered.is_error
        payload = tool_payload(delivered)
        assert payload['status'] == 'delivered'
        assert payload['share_id'] == issued['share_id']
        assert payload['sha256'] == issued['sha256']
        assert json.loads(payload['packet'])['background'][0]['content'] == 'Synthetic decision skill'

    asyncio.run(asyncio.wait_for(scenario(), timeout=60))
