"""One leased page per transaction; independent processes cannot commit the same lease."""
import json
import time
import threading
import uuid
from .store import Store
from .connectors import AccessDenied, RetryLater, WindowsVault, Fixture, GitHub, Feishu, LocalDir
from .mail import QQ


CONNECTORS={'fixture':Fixture,'imported':Fixture,'github':GitHub,'qq':QQ,'feishu':Feishu,'localdir':LocalDir}


def connector(store,source,vault=None):
    with store.db() as db:
        row=db.execute('SELECT * FROM sources WHERE id=?',(source,)).fetchone()
    if not row:
        raise ValueError('Unknown source')
    credential={} if row['kind'] in ('fixture','imported','localdir') else (vault or WindowsVault()).get(row['credential_ref'])
    return CONNECTORS[row['kind']](json.loads(row['config']),credential,store,source)


def step(store=None,vault=None,source=None):
    if store is None:
        raise ValueError('Explicit bus data directory required')
    job=store.claim(source)
    if not job:
        return {'worked':False}
    reader=None
    finished=threading.Event()
    def renew():
        while not finished.wait(30):
            with store.db() as db:
                db.execute('UPDATE jobs SET lease_until=? WHERE source=? AND collection=? AND lease=?',
                           (time.time()+180,job['source'],job['collection'],job['lease']))
    heartbeat=threading.Thread(target=renew,daemon=True)
    heartbeat.start()
    try:
        reader=connector(store,job['source'],vault)
        page=reader.page(json.loads(job['collection_config']),json.loads(job['cursor']))
        store.commit_page(job,page.records,page.cursor,page.complete,page.status,
                          inventory_complete=page.inventory_complete)
        return {'worked':True,'source':job['source'],'collection':job['collection'],
                'saved':len(page.records),'complete':page.complete}
    except AccessDenied as exc:
        store.fail(job,str(exc),blocked=True)
        return {'worked':True,'status':'blocked','source':job['source'],'reason':str(exc)}
    except RetryLater as exc:
        store.fail(job,'platform_retry',retry_after=exc.seconds)
        return {'worked':True,'status':'retry_scheduled','source':job['source']}
    except Exception as exc:
        # Never log upstream response bodies, tokens, email text or exception messages.
        # A local folder is revocation-sensitive: without a successful scan its
        # cache cannot be proven to match the disk, so the collection is withdrawn
        # from reads until a later sync succeeds. Platform caches keep serving,
        # labelled stale, as before.
        store.fail(job,'sync_error_'+type(exc).__name__,suspend=job['kind']=='localdir')
        return {'worked':True,'status':'retry_scheduled','error_type':type(exc).__name__,'source':job['source']}
    finally:
        finished.set()
        heartbeat.join(timeout=2)
        if reader:
            reader.close()


def run(root, stopped):
    store=Store(root)
    identifier=uuid.uuid4().hex
    store.heartbeat(identifier)
    def pulse():
        while not stopped.wait(10):
            store.heartbeat(identifier)
    thread=threading.Thread(target=pulse,daemon=True)
    thread.start()
    try:
        while not stopped.is_set():
            try:
                result=step(store)
            except Exception:
                result={'worked':False}
            stopped.wait(.2 if result['worked'] else 5)
    finally:
        stopped.set()
        thread.join(timeout=2)
        store.heartbeat(identifier,stopped=True)
