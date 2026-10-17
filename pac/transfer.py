"""Owner-only verified archives. Restore only into a new directory; no credentials."""
from pathlib import Path
import hashlib
import json
import sqlite3
import tempfile
import zipfile
import shutil
from contextlib import contextmanager

@contextmanager
def database(*args,**kwargs):
    db=sqlite3.connect(*args,**kwargs)
    try:
        with db: yield db
    finally: db.close()
from .profile import Store
from .store import encode

def snapshot(source, target):
    with database(Path(source).resolve().as_uri()+'?mode=ro',uri=True) as src, database(target) as dst: src.backup(dst)

def backup(store, destination):
    destination=Path(destination)
    if destination.exists():raise ValueError('备份文件已存在，请选择新文件名')
    with tempfile.TemporaryDirectory() as tmp:
        base=Path(tmp)
        with store.db():
            # Hold the memory write lock first, then the bus write lock - the
            # same order the decision service uses, so no cycle can form with
            # any other writer. The bus lock keeps the sync worker from
            # committing rows between the two snapshots, which previously
            # could leave the backup with profile rows whose cited bus
            # versions were missing from it.
            with store.bus.db() as bus:
                bus.execute('BEGIN IMMEDIATE')
                snapshot(store.bus.root/'bus.sqlite3',base/'bus.sqlite3')
                snapshot(store.path,base/'memory.sqlite3')
        with database(base/'memory.sqlite3') as db:
            db.execute("UPDATE clients SET digest='requires-reauthorization-'||id,revoked=1")
            if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='decision_shares'").fetchone():
                db.execute("UPDATE decision_shares SET status='invalidated',packet=NULL "
                           "WHERE status='available' AND mode='agent'")
        with database(base/'bus.sqlite3') as db:
            db.execute('UPDATE sources SET credential_ref=NULL')
            db.execute("UPDATE collections SET authorized=0,status='blocked',error='restore_requires_authorization' WHERE source IN (SELECT id FROM sources WHERE kind NOT IN ('fixture','imported'))")
            db.execute('UPDATE jobs SET lease=NULL,lease_until=0')
            objects=[r[0] for r in db.execute('SELECT DISTINCT object FROM versions')]
        files={'memory.sqlite3':base/'memory.sqlite3','bus/bus.sqlite3':base/'bus.sqlite3'}
        files.update({'bus/objects/'+x:store.bus.root/'objects'/x for x in objects})
        manifest={name:hashlib.sha256(p.read_bytes()).hexdigest() for name,p in files.items()}
        destination.parent.mkdir(parents=True,exist_ok=True)
        with zipfile.ZipFile(destination,'x',zipfile.ZIP_DEFLATED) as z:
            for name,p in files.items():z.write(p,name)
            z.writestr('manifest.json',json.dumps({'format_version':2,'credentials_included':False,'sha256':manifest}))
    with store.db() as db:
        store._config_audit(db,'backup',str(destination),
                            '{"credentials_included":false}')
    return {'path':str(destination),'credentials_included':False}

def restore(archive, destination):
    target=Path(destination).resolve()
    if target.exists():raise ValueError('请恢复到尚不存在的新目录，不能覆盖正在使用的数据')
    with zipfile.ZipFile(archive) as z:
        names=z.namelist()
        if len(names)!=len(set(names)) or sum(x.file_size for x in z.infolist())>2_000_000_000:raise ValueError('备份重复或过大')
        manifest=json.loads(z.read('manifest.json'))
        if manifest.get('format_version')!=2:raise ValueError('备份格式不支持')
        if set(names)!={'manifest.json',*manifest['sha256']}:raise ValueError('备份清单不匹配')
        for name,digest in manifest['sha256'].items():
            if name not in ('memory.sqlite3','bus/bus.sqlite3') and not (name.startswith('bus/objects/') and len(name)==76 and all(c in '0123456789abcdef' for c in name[12:])):raise ValueError('备份路径非法')
            if hashlib.sha256(z.read(name)).hexdigest()!=digest:raise ValueError('备份校验失败')
        target.parent.mkdir(parents=True,exist_ok=True)
        with tempfile.TemporaryDirectory(dir=target.parent) as tmp:
            stage=Path(tmp)/'restored';stage.mkdir()
            for name in manifest['sha256']:
                p=stage/name;p.parent.mkdir(parents=True,exist_ok=True);p.write_bytes(z.read(name))
            # Never trust incoming credential hashes, even with a matching checksum.
            with database(stage/'memory.sqlite3') as db:
                db.execute("UPDATE clients SET revoked=1,digest='requires-reauthorization-'||id")
                if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='decision_shares'").fetchone():
                    db.execute("UPDATE decision_shares SET status='invalidated',packet=NULL "
                               "WHERE status='available' AND mode='agent'")
            with database(stage/'bus/bus.sqlite3') as db:
                db.execute('UPDATE sources SET credential_ref=NULL')
                db.execute("UPDATE collections SET authorized=0,status='blocked' WHERE source IN (SELECT id FROM sources WHERE kind NOT IN ('fixture','imported'))")
            stage.rename(target)
    restored=Store(target)
    with restored.db() as db:
        restored._config_audit(db,'restore',str(archive),'{"credentials_included":false}')
    return {'path':str(target),'status':'restored_reauthorize_clients_and_platforms'}

def migration_preview(source_root):
    root=Path(source_root).resolve()
    bus=root/'bus.sqlite3' if (root/'bus.sqlite3').is_file() else root/'bus'/'bus.sqlite3'
    if not bus.is_file():raise ValueError('此目录没有来源资料库，请选择旧版 bus 数据文件夹')
    with database(bus.as_uri()+'?mode=ro',uri=True) as db:
        rows=[{'id':r[0],'label':r[1],'kind':r[2],'count':r[3]} for r in db.execute('SELECT s.id,s.label,s.kind,(SELECT count(*) FROM items i WHERE i.source=s.id) FROM sources s')]
    return {'database':str(bus),'sources':rows,'credentials_copied':False,'new_agents_inherit_grants':False}

def migrate_sources(store, source_root, source_ids):
    preview=migration_preview(source_root)
    if not source_ids or set(source_ids)-{x['id'] for x in preview['sources']}:raise ValueError('请选择存在的来源')
    origin=Path(preview['database'])
    if origin.resolve()==(store.bus.root/'bus.sqlite3').resolve():raise ValueError('不能从当前资料库迁移到自身')
    # Read the target's client ids before taking the bus write lock, so the
    # memory-then-bus lock order is never violated.
    with store.db() as mem:
        existing_clients={r[0] for r in mem.execute('SELECT id FROM clients')}
    with tempfile.TemporaryDirectory() as tmp:
        snap=Path(tmp)/'bus.sqlite3';snapshot(origin,snap)
        with database(snap) as src,store.bus.db() as dst:
            dst.execute('BEGIN IMMEDIATE')
            if any(dst.execute('SELECT 1 FROM sources WHERE id=?',(x,)).fetchone() for x in source_ids):raise ValueError('来源已存在，不会覆盖；请取消重复选择')
            marks=','.join('?' for _ in source_ids)
            items=[r[0] for r in src.execute('SELECT id FROM items WHERE source IN ('+marks+')',source_ids)]
            skipped_grants=0
            for table in ('sources','collections','grants','items','events','jobs','diagnostics'):
                columns=[r[1] for r in src.execute('PRAGMA table_info('+table+')')]
                if not columns:continue
                key='id' if table=='sources' else 'source'
                for row in src.execute('SELECT * FROM '+table+' WHERE '+key+' IN ('+marks+')',source_ids):
                    data=dict(zip(columns,row))
                    # An old grant names an old client. If the target store has
                    # a client with that id (restored-from-backup stores do),
                    # copying the grant would silently hand it old source
                    # access. Skip and count those instead.
                    if table=='grants' and data['client'] in existing_clients:
                        skipped_grants+=1
                        continue
                    if table=='events':data.pop('seq',None)
                    if table=='sources':data['credential_ref']=None
                    if table=='collections' and src.execute('SELECT kind FROM sources WHERE id=?',(data['source'],)).fetchone()[0] not in ('fixture','imported'):data.update(authorized=0,status='blocked',error='migration_requires_authorization')
                    if table=='jobs':data.update(lease=None,lease_until=0)
                    dst.execute('INSERT INTO '+table+' ('+','.join(data)+') VALUES ('+','.join('?' for _ in data)+')',list(data.values()))
            for identifier in items:
                for row in src.execute('SELECT id,version,object FROM versions WHERE id=?',(identifier,)):
                    digest=row[2]
                    if len(digest)!=64 or any(c not in '0123456789abcdef' for c in digest):raise ValueError('原始对象名称非法')
                    data=(origin.parent/'objects'/digest).read_bytes()
                    if hashlib.sha256(data).hexdigest()!=digest:raise ValueError('原始对象损坏')
                    (store.bus.root/'objects'/digest).write_bytes(data)
                    dst.execute('INSERT INTO versions VALUES(?,?,?)',row)
            from .bus.store import terms
            for r in dst.execute('SELECT id,title,body FROM items WHERE source IN ('+marks+')',source_ids).fetchall():
                dst.execute('INSERT INTO search VALUES(?,?)',(r[0],terms((r[1] or '')+' '+(r[2] or ''))))
    with store.db() as db:
        store._config_audit(db,'migration:apply',str(source_root),
                            encode({'sources':source_ids,'skipped_grants':skipped_grants}))
    return {'status':'copied_reauthorize_platforms','sources':source_ids,'new_agent_access':False,
            'skipped_grants':skipped_grants}
