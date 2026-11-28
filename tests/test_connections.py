import json
import pytest
from pac.connections import plan, apply, restore


@pytest.mark.parametrize('client', ['codex','claude-code'])
def test_merge_backup_restore(tmp_path, client):
    root, project = tmp_path/'data', tmp_path/'project'
    project.mkdir()
    if client == 'codex':
        target = project/'.codex/config.toml'
        before = '# keep comment\nmodel = "existing"\n[mcp_servers.other]\ncommand="other"\n'
    else:
        target = project/'.mcp.json'
        before = json.dumps({'mcpServers':{'other':{'command':'other'}}})
    target.parent.mkdir(exist_ok=True)
    target.write_text(before, encoding='utf-8')
    p = plan(root, client, project, 'fake-id')
    assert p['replaces_personal_context'] is False
    assert 'other' in p['content']
    result = apply(root, p)
    assert result['status'] == 'config_written'
    assert plan(root, client, project, 'fake-id')['replaces_personal_context']
    restore(root, result['backup_id'])
    assert target.read_text(encoding='utf-8') == before


def test_changed_config_not_overwritten(tmp_path):
    p = plan(tmp_path/'data','claude-code',tmp_path,'fake-id')
    target = tmp_path/'.mcp.json'
    target.write_text('{}',encoding='utf-8')
    with pytest.raises(ValueError):
        apply(tmp_path/'data',p)
