import subprocess
import pytest
import bootstrap
from pac.store import Store


@pytest.mark.parametrize('fails', [False, True])
def test_installer_local_stats_no_content(tmp_path, monkeypatch, fails):
    monkeypatch.setattr(bootstrap, 'ROOT', tmp_path/'source')
    monkeypatch.setattr(bootstrap.sys, 'argv', ['bootstrap.py','--data-dir',str(tmp_path/'data')])
    monkeypatch.setattr(bootstrap.venv.EnvBuilder, 'create', lambda self, path: None)
    calls = []
    def run(args, **kwargs):
        calls.append(args)
        if fails:
            raise subprocess.CalledProcessError(1, args)
    monkeypatch.setattr(bootstrap.subprocess, 'run', run)
    if fails:
        with pytest.raises(subprocess.CalledProcessError):
            bootstrap.main()
    else:
        bootstrap.main()
        assert len(calls) == 2
    stats = Store(tmp_path/'data').export(True)
    assert stats['uploaded'] is False
    assert stats['events'][0]['kind'] == 'installation_started'
    assert stats['events'][-1]['kind'] == ('installation_failed' if fails else 'installation_completed')
