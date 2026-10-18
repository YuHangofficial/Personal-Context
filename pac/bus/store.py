"""Durable records, transactional checkpoints and collection-scoped retrieval."""
from contextlib import contextmanager
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import sqlite3
import time
import uuid

from .support import atomic_write
from .status import cache_read, freshness, interval, collection_status


def now():
    return datetime.now(timezone.utc).isoformat()


def dumps(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'))


def terms(text):
    result = re.findall(r'[a-z0-9_]+', text.lower())
    for run in re.findall(r'[\u3400-\u9fff]+', text):
        result.extend(run[i:i+2] for i in range(len(run)-1))
    return ' '.join(result)


class Unavailable(ValueError):
    """Indistinguishable missing/unauthorized record."""


class Store:
    def __init__(self, root):
        self.root = Path(root).resolve()
        self.root.mkdir(parents=True, exist_ok=True)
        (self.root / 'objects').mkdir(exist_ok=True)
        with self.db() as db:
            db.executescript('''
                CREATE TABLE IF NOT EXISTS schema_version(version INTEGER PRIMARY KEY);
                INSERT OR IGNORE INTO schema_version VALUES(4);
                CREATE TABLE IF NOT EXISTS sources(id TEXT PRIMARY KEY, kind TEXT NOT NULL,
                    label TEXT NOT NULL, config TEXT NOT NULL, credential_ref TEXT, enabled INTEGER DEFAULT 1);
                CREATE TABLE IF NOT EXISTS collections(source TEXT, id TEXT, config TEXT NOT NULL,
                    status TEXT DEFAULT 'pending', last_success TEXT, error TEXT,
                    authorized INTEGER NOT NULL DEFAULT 0,
                    PRIMARY KEY(source,id), FOREIGN KEY(source) REFERENCES sources(id));
                CREATE TABLE IF NOT EXISTS grants(client TEXT, source TEXT, collection TEXT,
                    operation TEXT, PRIMARY KEY(client,source,collection,operation));
                CREATE TABLE IF NOT EXISTS items(id TEXT PRIMARY KEY, source TEXT, collection TEXT,
                    native_id TEXT, kind TEXT, title TEXT, body TEXT, thread TEXT, occurred_at TEXT,
                    updated_at TEXT, fetched_at TEXT, version TEXT, visibility TEXT, record TEXT,
                    UNIQUE(source,collection,native_id));
                CREATE INDEX IF NOT EXISTS items_scope ON items(source,collection,visibility);
                CREATE INDEX IF NOT EXISTS items_thread ON items(thread);
                CREATE VIRTUAL TABLE IF NOT EXISTS search USING fts5(id UNINDEXED, tokens);
                CREATE TABLE IF NOT EXISTS versions(id TEXT, version TEXT, object TEXT,
                    PRIMARY KEY(id,version));
                CREATE TABLE IF NOT EXISTS events(seq INTEGER PRIMARY KEY AUTOINCREMENT, id TEXT,
                    source TEXT, collection TEXT, version TEXT, visibility TEXT, at TEXT);
                CREATE TABLE IF NOT EXISTS jobs(source TEXT, collection TEXT, cursor TEXT DEFAULT '{}',
                    due REAL DEFAULT 0, lease TEXT, lease_until REAL DEFAULT 0, failures INTEGER DEFAULT 0,
                    PRIMARY KEY(source,collection));
                CREATE TABLE IF NOT EXISTS cursors(token TEXT PRIMARY KEY, client TEXT, seq INTEGER);
                CREATE TABLE IF NOT EXISTS http_cache(key TEXT PRIMARY KEY, etag TEXT, body TEXT);
            ''')
            db.execute('CREATE TABLE IF NOT EXISTS diagnostics(source TEXT, collection TEXT, result TEXT, checked_at TEXT, provider_contacted INTEGER, PRIMARY KEY(source,collection))')
            db.execute('CREATE TABLE IF NOT EXISTS workers(id TEXT PRIMARY KEY, heartbeat REAL, stopped INTEGER DEFAULT 0)')
            if 'last_completed' not in {r['name'] for r in db.execute('PRAGMA table_info(collections)')}:
                db.execute('ALTER TABLE collections ADD COLUMN last_completed TEXT')
            if 'authorized' not in {r['name'] for r in db.execute('PRAGMA table_info(collections)')}:
                db.execute('ALTER TABLE collections ADD COLUMN authorized INTEGER NOT NULL DEFAULT 0')
            if {r[0] for r in db.execute('SELECT version FROM schema_version')} != {4}:
                raise ValueError('Unsupported bus database schema')

    @contextmanager
    def db(self):
        db = sqlite3.connect(self.root / 'bus.sqlite3', timeout=30)
        db.row_factory = sqlite3.Row
        db.execute('PRAGMA journal_mode=WAL')
        db.execute('PRAGMA foreign_keys=ON')
        try:
            with db:
                yield db
        finally:
            db.close()

    def _audit(self, client, action, allowed, detail=None):
        with self.db() as db:
            db.execute('CREATE TABLE IF NOT EXISTS access_audit(at TEXT,client TEXT,action TEXT,allowed INTEGER)')
            db.execute('INSERT INTO access_audit VALUES(?,?,?,?)',(now(),client,action,int(allowed)))
            db.execute('DELETE FROM access_audit WHERE rowid NOT IN (SELECT rowid FROM access_audit ORDER BY rowid DESC LIMIT 1000)')

    def configure(self, source, kind, label, config, collections, credential_ref=None):
        if not re.fullmatch(r'[a-zA-Z0-9_-]{1,64}', source):
            raise ValueError('Invalid source ID')
        if kind not in ('github', 'qq', 'feishu', 'fixture', 'imported', 'localdir'):
            raise ValueError('Unsupported connector')
        if not collections or len({c['id'] for c in collections}) != len(collections):
            raise ValueError('Choose distinct, explicit collections')
        with self.db() as db:
            old = db.execute('SELECT * FROM sources WHERE id=?', (source,)).fetchone()
            if old and (old['kind'] != kind or old['config'] != dumps(config)):
                raise ValueError('Use a new source ID when changing account configuration')
            db.execute('INSERT INTO sources(id,kind,label,config,credential_ref) VALUES(?,?,?,?,?) '
                       'ON CONFLICT(id) DO UPDATE SET label=excluded.label,credential_ref=excluded.credential_ref',
                       (source, kind, label, dumps(config), credential_ref))
            db.execute("UPDATE collections SET status='disabled' WHERE source=?", (source,))
            for c in collections:
                if not c['id'] or len(c['id']) > 500:
                    raise ValueError('Invalid collection')
                existing = db.execute('SELECT config FROM collections WHERE source=? AND id=?', (source,c['id'])).fetchone()
                if existing and existing['config'] != dumps(c):
                    raise ValueError('Use a new collection ID when changing its scope')
                db.execute("INSERT INTO collections(source,id,config) VALUES(?,?,?) ON CONFLICT(source,id) DO UPDATE SET status='pending',error=NULL",
                           (source, c['id'], dumps(c)))
                db.execute('INSERT OR IGNORE INTO jobs(source,collection) VALUES(?,?)', (source,c['id']))
                db.execute('UPDATE jobs SET due=0 WHERE source=? AND collection=?', (source,c['id']))

    def grant(self, client, source, collection, operations):
        if not operations or set(operations) - {'read','search','changes'}:
            raise ValueError('Operations: read, search, changes')
        with self.db() as db:
            if not db.execute('SELECT 1 FROM collections WHERE source=? AND id=?',(source,collection)).fetchone():
                raise ValueError('Unknown collection')
            db.executemany('INSERT OR IGNORE INTO grants VALUES(?,?,?,?)',
                           [(client,source,collection,op) for op in operations])

    def revoke(self, client, source=None, collection=None):
        with self.db() as db:
            db.execute('DELETE FROM grants WHERE client=? AND (? IS NULL OR source=?) AND (? IS NULL OR collection=?)',
                       (client,source,source,collection,collection))

    def allowed(self, client, source, collection, operation='read'):
        with self.db() as db:
            return bool(db.execute('''SELECT 1 FROM collections c JOIN sources s ON s.id=c.source
                JOIN grants g ON g.source=c.source AND g.collection=c.id
                WHERE g.client=? AND g.operation=? AND c.source=? AND c.id=? AND s.enabled=1
                AND c.authorized=1 AND c.status NOT IN ('blocked','disabled','pending')''', (client,operation,source,collection)).fetchone())

    @staticmethod
    def acl(client, operation, alias='i'):
        return (f'''EXISTS(SELECT 1 FROM grants g JOIN collections c ON c.source=g.source AND c.id=g.collection
            JOIN sources s ON s.id=c.source WHERE g.client=? AND g.operation=? AND g.source={alias}.source
            AND g.collection={alias}.collection AND s.enabled=1 AND c.authorized=1 AND c.status NOT IN ('blocked','disabled','pending'))''',
                [client,operation])

    def worker_status(self):
        with self.db() as db:
            row=db.execute('SELECT max(heartbeat) last_seen FROM workers WHERE stopped=0').fetchone()
        stamp=row['last_seen']
        return {'status':'running' if stamp and 0<=time.time()-stamp<=45 else 'not_observed',
                'last_heartbeat_at':datetime.fromtimestamp(stamp,timezone.utc).isoformat() if stamp else None,
                'basis':'heartbeat_within_45_seconds',
                'note':'Heartbeat indicates process liveness, not successful synchronization.'}

    def heartbeat(self, identifier, stopped=False):
        with self.db() as db:
            db.execute('INSERT OR REPLACE INTO workers VALUES(?,?,?)',(identifier,time.time(),int(stopped)))

    def sources(self, client):
        with self.db() as db:
            rows = db.execute('''SELECT s.id,s.kind,s.label,s.enabled,c.id collection,c.status,c.last_success,c.error,
                c.config,c.authorized,c.last_completed FROM sources s JOIN collections c ON s.id=c.source
                WHERE EXISTS (SELECT 1 FROM grants g WHERE g.client=? AND g.source=s.id AND g.collection=c.id)
                ORDER BY s.id,c.id''',(client,)).fetchall()
            result=[]
            for row in rows:
                can_count=bool(db.execute("SELECT 1 FROM grants WHERE client=? AND source=? AND collection=? AND operation IN ('read','search')",
                                         (client,row['id'],row['collection'])).fetchone())
                result.append(collection_status(db,row,can_count))
                result[-1]['operations']=[r[0] for r in db.execute('SELECT operation FROM grants WHERE client=? AND source=? AND collection=? ORDER BY operation',
                                                               (client,row['id'],row['collection']))]
        self._audit(client,'bus:sources',True,{'count':len(rows)})
        return {'sources':result,'worker':self.worker_status(),**cache_read()}

    def admin_status(self):
        with self.db() as db:
            rows=db.execute('''SELECT s.id,s.kind,s.label,s.enabled,c.id collection,c.status,c.last_success,c.error,
                c.config,c.authorized,c.last_completed FROM sources s JOIN collections c ON s.id=c.source ORDER BY s.id,c.id''').fetchall()
            result=[collection_status(db,row) for row in rows]
            for item in result:
                item['readers']=[r[0] for r in db.execute('''SELECT DISTINCT client FROM grants
                    WHERE source=? AND collection=? AND operation='read' ORDER BY client''',
                    (item['id'],item['collection']))]
        return {'collections':result,'worker':self.worker_status(),**cache_read()}

    def claim(self, source=None):
        with self.db() as db:
            db.execute('BEGIN IMMEDIATE')
            job = db.execute('''SELECT j.*,s.kind,s.config source_config,s.credential_ref,c.config collection_config
                FROM jobs j JOIN sources s ON j.source=s.id JOIN collections c ON c.source=j.source AND c.id=j.collection
                WHERE s.enabled=1 AND c.status NOT IN ('blocked','disabled') AND j.due<=? AND j.lease_until<?
                AND (? IS NULL OR j.source=?) ORDER BY j.due LIMIT 1''',(time.time(),time.time(),source,source)).fetchone()
            if not job:
                return None
            job = dict(job)
            job['lease'] = secrets.token_hex(16)
            db.execute('UPDATE jobs SET lease=?,lease_until=? WHERE source=? AND collection=?',
                       (job['lease'],time.time()+180,job['source'],job['collection']))
            return job

    def commit_page(self, job, records, cursor, complete=False, status='ok',
                    inventory_complete=False):
        """Raw blobs are durable before a single transaction commits records and checkpoint.

        When the page carries a complete inventory (`inventory_complete`), the
        same transaction also tombstones active cached items the inventory no
        longer lists: their upstream file was deleted, renamed or moved out of
        the authorized root. Reads and search already filter on
        `visibility='active'`, so a tombstoned item stops being served
        atomically with the rest of the page; the deletion is visible on the
        changes stream. Historical versions stay untouched.
        """
        prepared = []
        for incoming in records:
            r = dict(incoming)
            native = str(r['native_id'])
            r.update(id=uuid.uuid5(uuid.NAMESPACE_URL, dumps([job['source'],job['collection'],native])).hex,
                     source=job['source'], collection=job['collection'], native_id=native)
            r.setdefault('visibility','active')
            r.setdefault('body','')
            r.setdefault('title','')
            r.setdefault('kind','document')
            r.setdefault('attachments',[])
            r.setdefault('missing_reasons',[])
            raw = r.pop('raw', {})
            canonical = dumps({'record':r,'raw':raw}).encode('utf-8')
            r['version'] = hashlib.sha256(canonical).hexdigest()
            blob = dumps({'record':r,'raw':raw}).encode('utf-8')
            digest = hashlib.sha256(blob).hexdigest()
            atomic_write(self.root/'objects'/digest, blob)
            r['fetched_at'] = now()
            prepared.append((r,digest))
        with self.db() as db:
            db.execute('BEGIN IMMEDIATE')
            if not db.execute('''SELECT 1 FROM jobs j JOIN collections c ON c.source=j.source AND c.id=j.collection
                              JOIN sources s ON s.id=j.source WHERE j.source=? AND j.collection=? AND j.lease=?
                              AND s.enabled=1 AND c.status NOT IN ('disabled','blocked')''',
                              (job['source'],job['collection'],job['lease'])).fetchone():
                raise RuntimeError('Job lease lost; checkpoint was not advanced')
            for r,digest in prepared:
                old = db.execute('SELECT version,visibility FROM items WHERE id=?',(r['id'],)).fetchone()
                fields = ('id','source','collection','native_id','kind','title','body','thread','occurred_at','updated_at','fetched_at','version','visibility')
                db.execute('INSERT OR REPLACE INTO items VALUES('+','.join('?' for _ in range(14))+')',
                           [r.get(k) for k in fields]+[dumps(r)])
                db.execute('DELETE FROM search WHERE id=?',(r['id'],))
                db.execute('INSERT INTO search VALUES(?,?)',(r['id'],terms(r['title']+' '+r['body'])))
                # A tombstoned item that comes back with byte-identical content has
                # the same version hash, so compare visibility too: the return is
                # a change the changes stream must report.
                if not old or old['version'] != r['version'] or old['visibility'] != r['visibility']:
                    db.execute('INSERT OR IGNORE INTO versions VALUES(?,?,?)',(r['id'],r['version'],digest))
                    db.execute('INSERT INTO events(id,source,collection,version,visibility,at) VALUES(?,?,?,?,?,?)',
                               (r['id'],r['source'],r['collection'],r['version'],r['visibility'],r['fetched_at']))
            if complete and inventory_complete:
                seen = {record['native_id'] for record, _digest in prepared}
                stale = db.execute("SELECT id,native_id,version FROM items WHERE source=? "
                                   "AND collection=? AND visibility='active'",
                                   (job['source'], job['collection'])).fetchall()
                for row in stale:
                    if row['native_id'] in seen:
                        continue
                    db.execute("UPDATE items SET visibility='deleted' WHERE id=?", (row['id'],))
                    db.execute('DELETE FROM search WHERE id=?', (row['id'],))
                    db.execute('INSERT INTO events(id,source,collection,version,visibility,at) '
                               'VALUES(?,?,?,?,?,?)',
                               (row['id'], job['source'], job['collection'],
                                row['version'], 'deleted', now()))
            interval = json.loads(job['collection_config']).get('interval_seconds',
                        300 if job['kind']=='qq' or json.loads(job['collection_config']).get('module') in ('chat','calendar') else 900)
            interval=max(interval,cursor.get('minimum_interval_seconds',0))
            db.execute('UPDATE jobs SET cursor=?,lease=NULL,lease_until=0,failures=0,due=? WHERE source=? AND collection=?',
                       (dumps(cursor), time.time()+max(30,interval) if complete else 0, job['source'],job['collection']))
            db.execute('UPDATE collections SET status=?,last_success=?,error=NULL,authorized=1 WHERE source=? AND id=?',
                       (status,now(),job['source'],job['collection']))
            if complete:
                db.execute('UPDATE collections SET last_completed=? WHERE source=? AND id=?',(now(),job['source'],job['collection']))

    def fail(self, job, code, blocked=False, retry_after=60, suspend=False):
        """Record a failed sync attempt.

        Three outcomes are kept apart on purpose:
          * `blocked`  - the source is inaccessible or unauthorized; the
            collection stops being served until the owner re-checks it;
          * `suspend`  - a sync failure for a source whose validity cannot be
            proven without a successful scan (local folders): the collection
            drops to `pending`, which is not served but is retried by the
            worker, and the next successful sync restores it on its own;
          * neither    - a transient failure of a platform cache, which stays
            served and is labelled `stale`.
        A failed sync never deletes anything; only a complete inventory does.
        """
        with self.db() as db:
            db.execute('BEGIN IMMEDIATE')
            if not db.execute('SELECT 1 FROM jobs WHERE source=? AND collection=? AND lease=?',
                              (job['source'],job['collection'],job['lease'])).fetchone():
                return
            c=db.execute('SELECT status FROM collections WHERE source=? AND id=?',(job['source'],job['collection'])).fetchone()
            if c['status'] in ('disabled','blocked'):
                db.execute('UPDATE jobs SET lease=NULL,lease_until=0 WHERE source=? AND collection=?',
                           (job['source'],job['collection']))
                return
            db.execute('UPDATE collections SET status=?,error=? WHERE source=? AND id=?',
                       ('blocked' if blocked else 'pending' if suspend else 'stale',
                        code,job['source'],job['collection']))
            if blocked:
                db.execute('UPDATE collections SET authorized=0 WHERE source=? AND id=?',(job['source'],job['collection']))
            db.execute('UPDATE jobs SET lease=NULL,lease_until=0,failures=failures+1,due=? WHERE source=? AND collection=?',
                       (time.time()+max(retry_after,min(3600,30*2**min(job['failures'],7))),job['source'],job['collection']))

    def item_active(self, identifier):
        """True while a cached item exists and has not been withdrawn upstream.

        Used by the profile layer so a memory derived from a source item stops
        being shared with an AI once that item is deleted or moved out of the
        authorized scope; an unknown id counts as not active.
        """
        with self.db() as db:
            row = db.execute('SELECT visibility FROM items WHERE id=?', (identifier,)).fetchone()
        return bool(row) and row['visibility'] == 'active'

    def decorate(self, row):
        r = json.loads(row['record'])
        sync=self.sync_status(r['source'],r['collection'])
        r.update(cache_read())
        r.update(sync=sync,truncated=False,total_chars=len(r['body']),reference={'id':r['id'],'version':r['version'],
                 'source':r['source'],'collection':r['collection'],'url':r.get('url'),
                 'local_locator':f"bus:{r['id']}"})
        r.pop('raw',None)
        return r

    def sync_status(self, source, collection):
        with self.db() as db:
            c = db.execute('SELECT c.status,c.last_success,c.error,c.config,s.kind FROM collections c JOIN sources s ON s.id=c.source WHERE c.source=? AND c.id=?',
                           (source,collection)).fetchone()
        sync=freshness(c['status'],c['last_success'],interval(c['kind'],json.loads(c['config'])))
        sync['error']=c['error']
        return sync

    def get(self, client, identifier):
        acl, params = self.acl(client,'read')
        with self.db() as db:
            row = db.execute(f"SELECT i.* FROM items i WHERE i.id=? AND i.visibility='active' AND {acl}",
                             [identifier]+params).fetchone()
        if not row:
            self._audit(client,'bus:item',False)
            raise Unavailable('Item unavailable')
        self._audit(client,'bus:item',True)
        return self.decorate(row)

    def search(self, client, query='', limit=20, offset=0, source=None, collection=None, kind=None,
               since=None, until=None, thread=None, operation='search', include_body=True):
        if len(query)>2000 or not 1<=limit<=100 or not 0<=offset<=100000:
            raise ValueError('Invalid query bounds')
        acl, params = self.acl(client,operation)
        where = [acl,"i.visibility='active'"]
        for key,value in [('source',source),('collection',collection),('kind',kind),('thread',thread)]:
            if value is not None:
                where.append(f'i.{key}=?')
                params.append(value)
        for comparison,value in [('>=',since),('<=',until)]:
            if value:
                normalized = datetime.fromisoformat(value.replace('Z','+00:00'))
                if normalized.tzinfo is None:
                    raise ValueError('Time filters require a timezone')
                where.append(f'julianday(i.occurred_at){comparison}julianday(?)')
                params.append(normalized.isoformat())
        if query.strip():
            tokens = terms(query).split()
            if tokens:
                where.append('i.id IN (SELECT id FROM search WHERE search MATCH ?)')
                params.append(' AND '.join('"'+t+'"' for t in dict.fromkeys(tokens)))
                for short in re.findall(r'[\u3400-\u9fff]+',query):
                    if len(short)==1:
                        where.append('instr(i.title || char(10) || i.body,?)>0')
                        params.append(short)
            else:
                where.append('instr(lower(i.title || char(10) || i.body),lower(?))>0')
                params.append(query)
        clause = ' AND '.join(where)
        with self.db() as db:
            count = db.execute('SELECT count(*) FROM items i WHERE '+clause,params).fetchone()[0]
            projection='i.*' if include_body else 'i.id,i.source,i.collection,i.kind,i.title,i.occurred_at,i.updated_at,i.fetched_at,i.version'
            rows = db.execute('SELECT '+projection+' FROM items i WHERE '+clause+' ORDER BY coalesce(i.occurred_at,i.fetched_at) DESC,i.id LIMIT ? OFFSET ?',
                              params+[limit,offset]).fetchall()
        results = []
        for row in rows:
            if not include_body:
                r=dict(row)
                r.update(body_included=False,**cache_read())
                r['sync']=self.sync_status(r['source'],r['collection'])
                r['reference']={k:r[k] for k in ('id','version','source','collection')}
                r['reference']['local_locator']='bus:'+r['id']
                results.append(r)
                continue
            r=self.decorate(row)
            r['total_chars']=len(r['body'])
            r['body']=r['body'][:1200]
            r['truncated']=len(r['body'])<r['total_chars']
            results.append(r)
        self._audit(client,'bus:search' if operation=='search' else 'bus:thread',True,{'count':count})
        return {'results':results,'count':count,'offset':offset,'next_offset':offset+limit if offset+limit<count else None,
                'include_body':include_body,**cache_read()}

    def thread(self, client, identifier, limit=50, offset=0):
        item = self.get(client,identifier)
        if not 1<=limit<=100 or not 0<=offset<=100000:
            raise ValueError('Invalid thread pagination')
        if item['kind']=='email':
            return self.mail_thread(client,item,limit,offset)
        if not item.get('thread'):
            return {'results':[item],'count':1,'next_offset':None,**cache_read()}
        result = self.search(client,limit=limit,offset=offset,source=item['source'],thread=item['thread'],operation='read')
        result['order']='newest_first'
        return result

    def mail_thread(self,client,item,limit,offset):
        """Resolve incomplete References chains using only authorized mail metadata."""
        acl,params=self.acl(client,'read')
        with self.db() as db:
            rows=db.execute(f'''SELECT i.id,i.thread,json_extract(i.record,'$.extra') extra
                FROM items i WHERE {acl} AND i.source=? AND i.kind='email' AND i.visibility='active' ''',
                params+[item['source']]).fetchall()
        by_token={}
        tokens_by_id={}
        for row in rows:
            extra=json.loads(row['extra'] or '{}')
            tokens={v for v in [row['thread'],extra.get('message_id'),extra.get('in_reply_to'),*extra.get('references',[])] if v}
            tokens_by_id[row['id']]=tokens
            for token in tokens:
                by_token.setdefault(token,set()).add(row['id'])
        found=set()
        queue=[item['id']]
        while queue:
            identifier=queue.pop()
            if identifier in found:
                continue
            found.add(identifier)
            for token in tokens_by_id.get(identifier,[]):
                queue.extend(by_token.pop(token,set())-found)
        with self.db() as db:
            # JSON table avoids SQL-variable limits for unusually large discussions.
            clause=f"{acl} AND i.visibility='active' AND i.id IN (SELECT value FROM json_each(?))"
            args=params+[dumps(sorted(found))]
            count=db.execute('SELECT count(*) FROM items i WHERE '+clause,args).fetchone()[0]
            rows=db.execute('SELECT i.* FROM items i WHERE '+clause+
                            ' ORDER BY coalesce(i.occurred_at,i.fetched_at) DESC,i.id LIMIT ? OFFSET ?',args+[limit,offset]).fetchall()
        results=[]
        for row in rows:
            record=self.decorate(row)
            record['body']=record['body'][:1200]
            record['truncated']=len(record['body'])<record['total_chars']
            results.append(record)
        self._audit(client,'bus:thread',True,{'count':count})
        return {'results':results,'count':count,'next_offset':offset+limit if offset+limit<count else None,'order':'newest_first',**cache_read()}

    def bundle(self, client, query='', ids=None, max_chars=16000):
        if not 1000<=max_chars<=48000 or len(ids or [])>100:
            raise ValueError('Budget is 1000..48000 body characters; at most 100 IDs')
        candidates = list(ids or [])
        query_omitted=0
        if query:
            matches=self.search(client,query,100)
            candidates += [r['id'] for r in matches['results']]
            query_omitted=max(0,matches['count']-len(matches['results']))
        results, omitted, used = [],[],0
        if query_omitted:
            omitted.append({'reason':'search_limit','count':query_omitted})
        for identifier in dict.fromkeys(candidates):
            try:
                r=self.get(client,identifier)
            except Unavailable:
                omitted.append({'id':identifier,'reason':'unavailable'})
                continue
            if used>=max_chars:
                omitted.append({'id':identifier,'reason':'budget'})
                continue
            r['total_chars']=len(r['body'])
            r['body']=r['body'][:max_chars-used]
            r['truncated']=len(r['body'])<r['total_chars']
            used+=len(r['body'])
            results.append(r)
        self._audit(client,'bus:bundle',True,{'count':len(results),'content_chars':used})
        return {'items':results,'omitted':omitted,'content_chars':used,'max_chars':max_chars,**cache_read(),
                'budget_unit':'body_characters','truncated':bool(omitted) or any(r['truncated'] for r in results)}

    def changes(self, client, cursor=None, limit=100):
        if not 1<=limit<=100:
            raise ValueError('Limit must be 1..100')
        acl,params=self.acl(client,'changes','e')
        with self.db() as db:
            seq=0
            if cursor:
                row=db.execute('SELECT seq FROM cursors WHERE token=? AND client=?',(cursor,client)).fetchone()
                if not row:
                    raise ValueError('Invalid cursor')
                seq=row[0]
            rows=db.execute(f'SELECT e.* FROM events e WHERE e.seq>? AND {acl} ORDER BY e.seq LIMIT ?',
                            [seq]+params+[limit+1]).fetchall()
            more=len(rows)>limit
            rows=rows[:limit]
            next_seq=rows[-1]['seq'] if rows else seq
            token=secrets.token_urlsafe(24)
            db.execute('INSERT INTO cursors VALUES(?,?,?)',(token,client,next_seq))
        self._audit(client,'bus:changes',True,{'count':len(rows)})
        return {'changes':[{k:r[k] for k in ('id','source','collection','version','visibility','at')} for r in rows],
                'cursor':token,'has_more':more,**cache_read()}
