"""Owner-triggered live probes, never implicit in Agent reads."""
import json
from .connectors import AccessDenied, RetryLater, WindowsVault
from .worker import CONNECTORS
from .store import now


def diagnose(store, source, vault=None):
    with store.db() as db:
        src=db.execute('SELECT * FROM sources WHERE id=?',(source,)).fetchone()
        rows=db.execute("SELECT * FROM collections WHERE source=? AND status!='disabled'",(source,)).fetchall()
    if not src:
        raise ValueError('Unknown source')
    if not src['enabled']:
        raise ValueError('Source disabled; explicitly resume before probing')
    results=[]
    for row in rows:
        reader=None
        contacted=False
        credential_ready=False
        result='unknown'
        try:
            credential={} if src['kind'] in ('fixture','imported','localdir') else (vault or WindowsVault()).get(src['credential_ref'])
            credential_ready=True
            # True means a provider check was attempted, not that it succeeded.
            contacted=src['kind'] not in ('fixture','imported')
            reader=CONNECTORS[src['kind']](json.loads(src['config']),credential,store,source)
            check=reader.diagnose(json.loads(row['config']))
            result='ok' if check['status']=='ok' else 'partial'
        except AccessDenied:
            result='unauthorized_or_unavailable' if credential_ready else 'credential_unavailable'
        except RetryLater:
            result='retry_later'
        except Exception:
            result='check_failed'
        finally:
            if reader:
                try:
                    reader.close()
                except Exception:
                    pass
        checked=now()
        with store.db() as db:
            db.execute('INSERT OR REPLACE INTO diagnostics VALUES(?,?,?,?,?)',(source,row['id'],result,checked,int(contacted)))
            if result in ('unauthorized_or_unavailable','credential_unavailable','partial'):
                db.execute("UPDATE collections SET status='blocked',authorized=0,error=? WHERE source=? AND id=? AND status!='disabled'",
                           (result,source,row['id']))
        results.append({'collection':row['id'],'status':result,'checked_at':checked,
                        'provider_contacted':contacted,'read_mode':'live_check',
                        'check_scope':'selected_collection_permissions; no full synchronization',
                        'cache_freshness_updated':False})
    return {'source':source,'checks':results,'read_mode':'live_check',
            'provider_contacted':any(r['provider_contacted'] for r in results),
            'note':'Success proves the checked operation at checked_at only; it does not refresh cached records.'}
