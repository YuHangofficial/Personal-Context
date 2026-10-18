"""Bounded, GET-only platform readers. Authentication POSTs cannot publish content."""
from dataclasses import dataclass, field
from datetime import datetime, timezone, timedelta
import base64
import copy
import hashlib
import json
import os
import re
import stat
import time
from pathlib import Path
from urllib.parse import quote, urlparse, urljoin

import httpx
from .store import dumps, now


class AccessDenied(Exception):
    pass


class RetryLater(Exception):
    def __init__(self, seconds=60):
        self.seconds=seconds


class Missing(Exception):
    pass


class Gone(Exception):
    pass


@dataclass
class Page:
    records: list = field(default_factory=list)
    cursor: dict = field(default_factory=dict)
    complete: bool = False
    status: str = 'ok'
    #: True when the page enumerates the *entire* collection, so anything the
    #: cache holds that this page does not list was really removed upstream and
    #: may be tombstoned. Only inventory-style connectors (LocalDir) set this;
    #: paginated platform connectors never claim it, because "not on this page"
    #: does not mean "deleted" there.
    inventory_complete: bool = False


class WindowsVault:
    """Only credential references are persisted in the database/configuration."""
    prefix='PersonalAIContext/Preview/'

    def get(self, reference):
        if not reference:
            raise AccessDenied('credential_required')
        try:
            import win32cred
            data=win32cred.CredRead(self.prefix+reference,win32cred.CRED_TYPE_GENERIC)
            blob=data['CredentialBlob']
            return json.loads(blob.decode('utf-16-le') if isinstance(blob,bytes) else blob)
        except (ImportError, OSError, ValueError) as exc:
            raise AccessDenied('credential_unavailable') from exc

    def put(self, reference, value):
        import win32cred
        win32cred.CredWrite({'Type':win32cred.CRED_TYPE_GENERIC,'TargetName':self.prefix+reference,
                            'CredentialBlob':dumps(value),'Persist':win32cred.CRED_PERSIST_LOCAL_MACHINE,
                            'UserName':'PersonalAIContext'},0)


class HTTP:
    def __init__(self, base, headers=None, store=None, account='', client=None):
        self.base=base.rstrip('/')
        self.client=client or httpx.Client(timeout=30,follow_redirects=False)
        self.headers=headers or {}
        self.store=store
        self.account=account

    def get(self, path, params=None, cache=False, _redirects=0):
        url=path if path.startswith('https://') else self.base+'/'+path.lstrip('/')
        if urlparse(url).netloc != urlparse(self.base).netloc or urlparse(url).scheme!='https':
            raise ValueError('Untrusted pagination host')
        key=hashlib.sha256(dumps([self.account,url,params]).encode()).hexdigest()
        saved=None
        headers=dict(self.headers)
        if cache and self.store:
            with self.store.db() as db:
                saved=db.execute('SELECT * FROM http_cache WHERE key=?',(key,)).fetchone()
            if saved and saved['etag']:
                headers['If-None-Match']=saved['etag']
        response=self.client.get(url,params=params,headers=headers)
        if response.status_code in (301,302,303,307,308):
            if _redirects>=5 or not response.headers.get('location'):
                raise ValueError('Invalid redirect chain')
            target=urljoin(str(response.request.url),response.headers['location'])
            return self.get(target,cache=cache,_redirects=_redirects+1)
        if response.status_code==304 and saved:
            return json.loads(saved['body']), dict(response.headers)
        if response.status_code==429 or (response.status_code==403 and
                (response.headers.get('x-ratelimit-remaining')=='0' or 'retry-after' in response.headers)):
            delay=max(60,float(response.headers.get('retry-after',60)),
                      float(response.headers.get('x-ratelimit-reset',0))-time.time())
            raise RetryLater(delay)
        if response.status_code==403 and 'secondary rate limit' in response.text.lower():
            raise RetryLater(120)
        if response.status_code in (401,403):
            raise AccessDenied('platform_authorization_denied')
        if response.status_code==404:
            raise Missing()
        if response.status_code==410:
            raise Gone()
        if response.status_code>=500:
            raise RetryLater()
        if response.status_code!=200:
            raise ValueError('Unexpected platform response status '+str(response.status_code))
        payload=response.json()
        if cache and self.store:
            # Save pagination headers too: a 304 still needs the original next link.
            packed={'payload':payload,'headers':{k:v for k,v in response.headers.items() if k in ('etag','link','x-poll-interval')}}
            with self.store.db() as db:
                db.execute('INSERT OR REPLACE INTO http_cache VALUES(?,?,?)',
                           (key,response.headers.get('etag'),dumps(packed)))
        return payload,{k:v for k,v in response.headers.items() if k in ('etag','link','x-poll-interval')}

    def cached_get(self,path,params=None):
        data,headers=self.get(path,params,cache=True)
        if isinstance(data,dict) and set(data)=={'payload','headers'}:
            return data['payload'],data['headers']
        return data,headers

    def close(self):
        self.client.close()


class Fixture:
    def __init__(self,config,credential=None,store=None,account='',**kwargs):
        self.config=config

    def diagnose(self,collection):
        return {'status':'ok','module':'fixture','real_account':False}

    def discover(self):
        return []

    def page(self,collection,cursor):
        records=self.config.get('records',[])
        offset=cursor.get('offset',0)
        page=records[offset:offset+2]
        complete=offset+2>=len(records)
        return Page(page,{} if complete else {'offset':offset+2},complete)

    def get_by_id(self,collection,native_id):
        return next((r for r in self.config.get('records',[]) if r['native_id']==native_id),None)

    def close(self):
        pass


class LocalDir:
    """Read-only local Markdown/text directory, chosen explicitly by the owner.

    Scans *.md / *.markdown / *.txt recursively, skipping hidden directories,
    bounded by file count and per-file size. No network, no writes.

    Scope is the real directory the owner picked and nothing else:
      * symbolic links and Windows directory junctions are never followed or
        read (a junction inside the root can point anywhere, and `os.walk`
        happily descends into it);
      * every directory and file must additionally resolve, link-free, to a
        path under the real root - defence in depth against any other alias;
      * if the root itself has since become a link to somewhere else, the
        stored authorization no longer describes where the files are, so the
        collection is refused (`localdir_root_changed`) instead of followed.

    The scan is a full inventory: the page marks `inventory_complete`, so a
    successful sync also tombstones cached items that no longer exist on disk
    (deleted, renamed, or moved out of the authorized root). A directory the
    walk cannot read fails the sync closed (AccessDenied) rather than silently
    producing a partial inventory that would look like mass deletion. A file
    that cannot be read stays in the inventory with an `unreadable` marker and
    no body, so it is neither deleted nor served with content this build could
    not verify. If the root holds more than MAX_FILES eligible files the
    collection is labelled `partial`, and the files past the cap are outside
    the effective scope (not served) until the folder is under the cap again.
    """
    MAX_FILES = 1000
    MAX_FILE_BYTES = 2 * 1024 * 1024
    SUFFIXES = ('.md', '.markdown', '.txt')

    def __init__(self, config, credential=None, store=None, account='', **kwargs):
        root = config.get('root') if isinstance(config, dict) else None
        if not isinstance(root, str) or not root.strip():
            raise AccessDenied('localdir_root_missing')
        self.root = Path(root).expanduser()
        if not self.root.is_absolute():
            raise AccessDenied('localdir_root_must_be_absolute')
        if not self.root.is_dir():
            raise AccessDenied('localdir_root_missing')
        # Sources.configure stores the already-resolved real path, so the stored
        # path and its resolution are identical. If they differ now, the chosen
        # folder was replaced by a link/junction after authorization.
        self.real_root = os.path.realpath(self.root)
        if os.path.normcase(self.real_root) != os.path.normcase(str(self.root)):
            raise AccessDenied('localdir_root_changed')

    @staticmethod
    def _is_link(path):
        """True for symlinks and Windows junctions (mount points); also when the
        entry cannot be inspected, because an uninspectable entry is not
        something we can prove stays inside the root.

        OneDrive-style placeholder files carry other reparse tags and are
        deliberately *not* treated as links.
        """
        try:
            info = os.lstat(path)
        except OSError:
            return True
        if stat.S_ISLNK(info.st_mode):
            return True
        return getattr(info, 'st_reparse_tag', 0) in (
            getattr(stat, 'IO_REPARSE_TAG_SYMLINK', 0xA000000C),
            getattr(stat, 'IO_REPARSE_TAG_MOUNT_POINT', 0xA0000003))

    def _inside(self, path):
        """True when `path` really lives under the real root, links resolved."""
        real = os.path.normcase(os.path.realpath(path))
        base = os.path.normcase(self.real_root)
        try:
            return os.path.commonpath([real, base]) == base
        except ValueError:      # different drives
            return False

    def diagnose(self, collection):
        found, truncated = self._scan()
        return {'status': 'ok', 'files': len(found), 'truncated': truncated}

    def _scan(self):
        """Return `(found, truncated)`; raises AccessDenied if the walk failed."""
        found = []
        errors = []
        truncated = False
        for dirpath, dirnames, filenames in os.walk(self.root, onerror=errors.append):
            kept = []
            for name in sorted(dirnames):
                if name.startswith('.'):
                    continue
                full = os.path.join(dirpath, name)
                if self._is_link(full) or not self._inside(full):
                    continue
                kept.append(name)
            dirnames[:] = kept
            for name in sorted(filenames):
                if not name.lower().endswith(self.SUFFIXES):
                    continue
                path = Path(dirpath) / name
                if self._is_link(path) or not self._inside(path):
                    continue
                try:
                    info = path.stat()
                except OSError:
                    continue
                if info.st_size > self.MAX_FILE_BYTES:
                    continue
                if len(found) >= self.MAX_FILES:
                    truncated = True
                    break
                found.append((path, info))
            if truncated:
                break
        if errors:
            # Fail closed: an unreadable subtree means this scan is not a
            # complete inventory, and an incomplete inventory must never be
            # mistaken for "everything else was deleted".
            raise AccessDenied('localdir_unreadable')
        return found, truncated

    def page(self, collection, cursor):
        found, truncated = self._scan()
        records = []
        for path, info in found:
            rel = path.relative_to(self.root).as_posix()
            try:
                occurred = datetime.fromtimestamp(info.st_mtime, timezone.utc).isoformat()
            except (OverflowError, OSError, ValueError):
                # An unusable timestamp must not fail the whole inventory: a
                # failed sync would withdraw every file from reads.
                occurred = None
            record = {'native_id': rel, 'title': path.stem, 'kind': 'document',
                      'occurred_at': occurred, 'updated_at': occurred,
                      'url': path.as_uri()}
            try:
                record['body'] = path.read_text(encoding='utf-8',
                                                errors='replace')[:self.MAX_FILE_BYTES]
            except OSError:
                # Still present in the inventory (so it is not tombstoned), but
                # no content is served until a later sync can read it again.
                record['body'] = ''
                record['missing_reasons'] = ['unreadable']
            records.append(record)
        return Page(records=records, cursor={'done': True}, complete=True,
                    status='partial' if truncated else 'ok', inventory_complete=True)

    def close(self):
        pass


class GitHub:
    def __init__(self,config,credential,store=None,account='',http=None,**kwargs):
        self.http=http or HTTP('https://api.github.com',{'Authorization':'Bearer '+credential['token'],
                    'Accept':'application/vnd.github+json','X-GitHub-Api-Version':'2022-11-28'},store,account)
        self.store=store
        self.account=account

    @staticmethod
    def repo(c):
        repo=c['id']
        if not re.fullmatch(r'[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+',repo):
            raise ValueError('Collection must be owner/repository')
        return '/repos/'+repo

    def diagnose(self,c):
        self.http.get(self.repo(c))
        # Repository visibility alone does not establish access to these modules.
        checks={}
        for module,path in [('issues','/issues'),('pulls','/pulls'),('commits','/commits')]:
            try:
                self.http.get(self.repo(c)+path,{'per_page':1})
                checks[module]='ok'
            except (AccessDenied,Missing):
                checks[module]='unauthorized_or_unavailable'
        return {'status':'ok' if all(v=='ok' for v in checks.values()) else 'partial','modules':checks}

    def discover(self):
        # Discovery is local-owner-only and never implicitly selects returned scopes.
        data,headers=self.http.get('/user/repos',{'per_page':100,'sort':'updated'})
        return {'collections':[{'id':r['full_name']} for r in data], 'next':headers.get('link')}

    def get_by_id(self,c,native_id):
        path=native_id
        if not path.startswith(self.repo(c)+'/') and path!=self.repo(c):
            raise ValueError('Record outside selected repository')
        return self.http.get(path)[0]

    def page(self,c,cursor):
        state=copy.deepcopy(cursor)
        base=self.repo(c)
        started=now()
        if not state.get('queue'):
            since=state.get('since') or (datetime.now(timezone.utc)-timedelta(days=90)).isoformat()
            state['cycle_started']=started
            state['queue']=[{'path':base,'kind':'repository'}, {'path':base+'/readme','kind':'readme'},
                            {'path':base+'/issues','kind':'issue','params':{'state':'all','since':since,'per_page':100}},
                            {'path':base+'/commits','kind':'commit','params':{'since':since,'per_page':100}}]
            # Daily refresh of known objects detects edits outside the incremental window.
            if self.store and time.time()-state.get('reconciled',0)>86400:
                with self.store.db() as db:
                    known=db.execute("SELECT native_id,kind,thread,record FROM items WHERE source=? AND collection=? AND visibility='active'",
                                     (self.account,c['id'])).fetchall()
                for r in known:
                    state['queue'].append({'path':r['native_id'],'kind':r['kind'],'thread':r['thread'],'reconcile':True})
                state['reconciled']=time.time()
        task=state['queue'].pop(0)
        records=[]
        try:
            payload,headers=self.http.cached_get(task['path'],task.get('params'))
        except Gone:
            if not task.get('reconcile'):
                raise AccessDenied('github_scope_gone')
            if self.store:
                with self.store.db() as db:
                    row=db.execute('SELECT record FROM items WHERE source=? AND collection=? AND native_id=?',
                                   (self.account,c['id'],task['path'])).fetchone()
                if row:
                    record=json.loads(row['record'])
                    for key in ('id','source','collection','version','fetched_at'):
                        record.pop(key,None)
                    record['visibility']='deleted'
                    records.append(record)
            payload,headers=None,{}
        except Missing:
            # GitHub masks permission loss as 404. Do not infer deletion from it.
            if task['kind']=='readme':
                if self.store:
                    with self.store.db() as db:
                        prior=db.execute('SELECT 1 FROM items WHERE source=? AND collection=? AND native_id=?',
                                         (self.account,c['id'],base+'/readme')).fetchone()
                    if prior:
                        raise AccessDenied('github_readme_missing_or_permission_revoked')
                payload,headers=None,{}
            else:
                raise AccessDenied('github_not_found_or_permission_revoked')
        if payload is not None:
            if headers.get('x-poll-interval','').isdigit():
                state['minimum_interval_seconds']=max(state.get('minimum_interval_seconds',0),int(headers['x-poll-interval']))
            values=payload if isinstance(payload,list) else [payload]
            for obj in values:
                kind=task['kind']
                if kind in ('comment','review','review_comment') and not task.get('reconcile'):
                    date=obj.get('updated_at') or obj.get('submitted_at') or obj.get('created_at')
                    if date and datetime.fromisoformat(date.replace('Z','+00:00')) < datetime.now(timezone.utc)-timedelta(days=90):
                        continue
                if kind=='issue' and obj.get('pull_request'):
                    kind='pull_request'
                path=task['path']
                if isinstance(payload,list):
                    if kind in ('issue','pull_request'):
                        path=base+'/issues/'+str(obj['number'])
                    elif kind=='commit':
                        path=base+'/commits/'+obj['sha']
                    else:
                        path=obj.get('url','').replace('https://api.github.com','')
                # PR details are normalized into the same logical issue identity.
                native_path=path
                thread=task.get('thread')
                if kind in ('issue','pull_request'):
                    thread=base+'/issues/'+str(obj['number'])
                    if not task.get('reconcile') and not task.get('detail'):
                        state['queue'].append({'path':thread+'/comments','kind':'comment','params':{'per_page':100},'thread':thread})
                        if kind=='pull_request':
                            pr=base+'/pulls/'+str(obj['number'])
                            state['queue'].extend([{'path':pr,'kind':'pull_request','thread':thread,'detail':True},
                                {'path':pr+'/reviews','kind':'review','thread':thread,'params':{'per_page':100}},
                                {'path':pr+'/comments','kind':'review_comment','thread':thread,'params':{'per_page':100}}])
                body=obj.get('body') or ''
                if kind=='readme':
                    body=base64.b64decode(obj.get('content','')).decode('utf-8',errors='replace') if obj.get('encoding')=='base64' else ''
                if kind=='repository':
                    body=obj.get('description') or ''
                if kind=='commit':
                    body=obj.get('commit',{}).get('message') or ''
                if kind=='commit':
                    # The commits detail API includes code patches; retain commit metadata only.
                    obj={k:v for k,v in obj.items() if k not in ('files','stats')}
                records.append({'native_id':native_path,'kind':kind,'title':obj.get('title') or obj.get('name') or body.split('\n')[0][:200],
                                'body':body,'thread':thread,'author':obj.get('user') or obj.get('author'),
                                'url':obj.get('html_url'),'occurred_at':obj.get('created_at') or obj.get('submitted_at') or obj.get('commit',{}).get('author',{}).get('date'),
                                'updated_at':obj.get('updated_at'),'attachments':[],
                                'extra':{k:obj[k] for k in ('state','merged_at','sha','number','in_reply_to_id') if k in obj},
                                'raw':obj})
            link=headers.get('link','')
            match=re.search(r'<([^>]+)>; rel="next"',link)
            if match:
                next_task=dict(task,path=match.group(1))
                next_task.pop('params',None)
                state['queue'].insert(0,next_task)
        complete=not state['queue']
        if complete:
            # overlap tolerates timestamp granularity and changes during pagination
            start=datetime.fromisoformat(state.pop('cycle_started'))-timedelta(minutes=5)
            state['since']=start.isoformat()
        return Page(records,state,complete)

    def close(self):
        self.http.close()


class Feishu:
    def __init__(self,config,credential,store=None,account='',http=None,**kwargs):
        self.config=config
        self.store=store
        self.account=account
        self.credential=credential
        self.http=http or HTTP('https://open.feishu.cn/open-apis',store=store,account=account)
        self.token=credential.get('user_access_token')
        self.expires=0

    def _get(self,path,params=None):
        if not self.token or (not self.credential.get('user_access_token') and time.time()>=self.expires):
            # This is token issuance, the only POST implemented in the connector.
            response=self.http.client.post('https://open.feishu.cn/open-apis/auth/v3/tenant_access_token/internal',
                    json={'app_id':self.credential['app_id'],'app_secret':self.credential['app_secret']},timeout=30)
            if response.status_code>=500:
                raise RetryLater()
            if response.status_code in (401,403):
                raise AccessDenied('feishu_app_authorization_required')
            data=response.json()
            if data.get('code') or not data.get('tenant_access_token'):
                raise AccessDenied('feishu_app_authorization_required')
            self.token=data['tenant_access_token']
            self.expires=time.time()+data.get('expire',7200)-120
        self.http.headers['Authorization']='Bearer '+self.token
        try:
            data,_=self.http.get(path,params)
        except Missing as exc:
            raise AccessDenied('feishu_not_found_or_permission_revoked') from exc
        if data.get('code'):
            code=int(data['code'])
            if code in (99991400,99991401):
                raise RetryLater()
            raise AccessDenied('feishu_permission_or_identity_required_'+str(code))
        return data.get('data',{})

    def diagnose(self,c):
        module=c['module']
        if module=='chat':
            self._get('/im/v1/messages',{'container_id_type':'chat','container_id':c['id'],'page_size':1})
        elif module=='calendar':
            self._get('/calendar/v4/calendars/'+quote(c['id'],safe='')+'/events',{'page_size':1})
        elif module=='docx':
            self._get('/docx/v1/documents/'+quote(c['id'],safe='')+'/raw_content')
        elif module=='folder':
            self._get('/drive/v1/files',{'folder_token':c['id'],'page_size':1})
        elif module=='wiki':
            self._get('/wiki/v2/spaces/get_node',{'token':c['id']})
        else:
            raise ValueError('Unsupported Feishu module')
        return {'status':'ok','module':module,'identity':'user' if self.credential.get('user_access_token') else 'application',
                'coverage':'selected_authorized_scope_only'}

    def discover(self):
        result={}
        for name,path in [('calendars','/calendar/v4/calendars'),('chats','/im/v1/chats'),('wiki_spaces','/wiki/v2/spaces')]:
            try:
                result[name]=self._get(path,{'page_size':50})
            except AccessDenied:
                result[name]={'status':'unauthorized'}
        return result

    def get_by_id(self,c,native_id):
        if c['module']=='calendar':
            return self._get('/calendar/v4/calendars/'+quote(c['id'],safe='')+'/events/'+quote(native_id,safe=''))
        if c['module']=='chat':
            return self._get('/im/v1/messages/'+quote(native_id,safe=''))
        return self._get('/docx/v1/documents/'+quote(native_id,safe='')+'/raw_content')

    def page(self,c,cursor):
        state=copy.deepcopy(cursor)
        module=c['module']
        if module in ('docx','folder','wiki'):
            return self._documents(c,state)
        if state.get('enrich'):
            return self._enrich(c,state)
        current=int(time.time())
        if not state.get('page_token'):
            # Full rolling window daily catches edits; incrementals overlap 10 minutes.
            full=current-state.get('reconciled',0)>86400 or module=='calendar'
            state['start']=current-90*86400 if full else state.get('last',current-90*86400)-600
            state['end']=current+90*86400 if module=='calendar' else current
            if full:
                state['reconciled']=current
                if self.store:
                    with self.store.db() as db:
                        rows=db.execute("SELECT native_id FROM items WHERE source=? AND collection=? AND visibility='active'",
                                        (self.account,c['id'])).fetchall()
                    state['recheck']=[r['native_id'] for r in rows]
        params={'page_size':100,'start_time':str(state['start']),'end_time':str(state['end'])}
        if state.get('page_token'):
            params['page_token']=state['page_token']
        if module=='chat':
            params.update(container_id_type='chat',container_id=c['id'],sort_type='ByCreateTimeAsc')
            data=self._get('/im/v1/messages',params)
        elif module=='calendar':
            data=self._get('/calendar/v4/calendars/'+quote(c['id'],safe='')+'/events',params)
        else:
            raise ValueError('Unsupported Feishu module')
        records=[]
        for obj in data.get('items',[]):
            if module=='chat':
                try:
                    content=json.loads(obj.get('body',{}).get('content','{}'))
                except ValueError:
                    content={}
                text,attachments=self.message_content(content)
                deleted=obj.get('deleted',False)
                record={'native_id':obj['message_id'],'kind':'message','title':text[:120], 'body':text,
                        'thread':obj.get('root_id') or obj.get('thread_id') or obj['message_id'],
                        'author':obj.get('sender'),'occurred_at':self.timestamp(obj.get('create_time'),1000),
                        'updated_at':self.timestamp(obj.get('update_time'),1000),'attachments':attachments,
                        'url':None,'visibility':'deleted' if deleted else 'active',
                        'extra':{'chat_id':obj.get('chat_id'),'parent_id':obj.get('parent_id'),'message_type':obj.get('msg_type')}}
            else:
                start=obj.get('start_time',{})
                record={'native_id':obj['event_id'],'kind':'event','title':obj.get('summary',''),'body':obj.get('description') or '',
                        'occurred_at':self.timestamp(start.get('timestamp')),'updated_at':None,'author':obj.get('organizer_calendar_id'),
                        'url':obj.get('app_link'),'visibility':'deleted' if obj.get('status')=='cancelled' else 'active',
                        'extra':{k:obj.get(k) for k in ('start_time','end_time','recurrence','attendees','status','organizer_calendar_id')},
                        'attachments':[]}
            record['raw']=obj
            records.append(record)
        state['page_token']=data.get('page_token') if data.get('has_more') else None
        if data.get('has_more') and not state['page_token']:
            raise ValueError('Platform omitted continuation token')
        window_complete=not state['page_token']
        state['window_complete']=window_complete
        if window_complete:
            state['last']=state['end']
        if module=='calendar':
            state['enrich']=[{'record':r,'module':'attendees'} for r in records if r['visibility']=='active']
            records=[r for r in records if r['visibility']!='active']
        if window_complete:
            state.setdefault('enrich',[]).extend({'id':i,'module':'recheck'} for i in state.pop('recheck',[]))
        complete=window_complete and not state.get('enrich')
        return Page(records,state,complete)

    def _enrich(self,c,state):
        task=state['enrich'].pop(0)
        records=[]
        if task['module']=='attendees':
            r=task['record']
            params={'page_size':100}
            if task.get('page_token'):
                params['page_token']=task['page_token']
            try:
                data=self._get('/calendar/v4/calendars/'+quote(c['id'],safe='')+'/events/'+quote(r['native_id'],safe='')+'/attendees',params)
                r['extra'].setdefault('attendees',[])
                if r['extra']['attendees'] is None:
                    r['extra']['attendees']=[]
                r['extra']['attendees'].extend(data.get('items',[]))
                if data.get('has_more'):
                    if not data.get('page_token'):
                        raise ValueError('Missing attendees page token')
                    state['enrich'].insert(0,dict(task,page_token=data['page_token']))
                else:
                    records.append(r)
            except AccessDenied:
                r.setdefault('missing_reasons',[]).append('attendees_not_authorized')
                records.append(r)
        else:
            identifier=task['id']
            # Per-ID reconciliation preserves old imported records outside the rolling window.
            data=self.get_by_id(c,identifier)
            values=data.get('items',[]) if c['module']=='chat' else [data.get('event',data)]
            for obj in values:
                if c['module']=='chat':
                    text,attachments=self.message_content(json.loads(obj.get('body',{}).get('content','{}')))
                    records.append({'native_id':obj['message_id'],'kind':'message','title':text[:120],'body':text,
                                    'thread':obj.get('root_id') or obj.get('thread_id') or obj['message_id'],
                                    'author':obj.get('sender'),'occurred_at':self.timestamp(obj.get('create_time'),1000),
                                    'updated_at':self.timestamp(obj.get('update_time'),1000),'attachments':attachments,
                                    'url':None,'visibility':'deleted' if obj.get('deleted') else 'active',
                                    'extra':{'chat_id':obj.get('chat_id'),'parent_id':obj.get('parent_id'),'message_type':obj.get('msg_type')},'raw':obj})
                elif obj.get('status')=='cancelled' and self.store:
                    with self.store.db() as db:
                        row=db.execute('SELECT record FROM items WHERE source=? AND collection=? AND native_id=?',
                                       (self.account,c['id'],identifier)).fetchone()
                    if row:
                        record=json.loads(row['record'])
                        for key in ('id','source','collection','version','fetched_at'):
                            record.pop(key,None)
                        record.update(visibility='deleted',raw=obj)
                        records.append(record)
        return Page(records,state,bool(state.get('window_complete')) and not state['enrich'],
                    'partial' if any(r.get('missing_reasons') for r in records) else 'ok')

    @staticmethod
    def timestamp(value,divisor=1):
        return datetime.fromtimestamp(int(value)/divisor,timezone.utc).isoformat() if value else None

    @staticmethod
    def message_content(content):
        text=[]
        attachments=[]
        def visit(value):
            if isinstance(value,dict):
                for key in ('text','title'):
                    if isinstance(value.get(key),str):
                        text.append(value[key])
                if value.get('file_key') or value.get('image_key'):
                    attachments.append({k:v for k,v in value.items() if k in ('file_key','image_key','file_name','duration','size')})
                for v in value.values():
                    if isinstance(v,(dict,list)):
                        visit(v)
            elif isinstance(value,list):
                for v in value:
                    visit(v)
        visit(content)
        return '\n'.join(text),attachments

    def _documents(self,c,state):
        if not state.get('queue'):
            state['queue']=[{'id':c['id'],'type':c['module']}]
            state['visited']=[]
            state['seen']=[]
        task=state['queue'].pop(0)
        identifier=task['id']
        typ=task['type']
        key=typ+':'+identifier+':'+task.get('page_token','')
        if key in state['visited']:
            return self._document_page(c,state,[])
        state['visited'].append(key)
        records=[]
        if typ=='folder':
            params={'folder_token':identifier,'page_size':100}
            if task.get('page_token'):
                params['page_token']=task['page_token']
            data=self._get('/drive/v1/files',params)
            for f in data.get('files',[]):
                state['queue'].append({'id':f['token'],'type':f['type'],'title':f.get('name'), 'parent':identifier,'url':f.get('url')})
            if data.get('has_more'):
                if not data.get('next_page_token'):
                    raise ValueError('Missing document page token')
                state['queue'].insert(0,dict(task,page_token=data['next_page_token']))
        elif typ=='wiki':
            node=self._get('/wiki/v2/spaces/get_node',{'token':identifier})['node']
            state['queue'].append({'id':node['obj_token'],'type':node['obj_type'],'title':node.get('title'),'parent':identifier})
            state['queue'].append({'id':identifier,'type':'wiki_children','space':node['space_id']})
        elif typ=='wiki_children':
            params={'parent_node_token':identifier,'page_size':50}
            if task.get('page_token'):
                params['page_token']=task['page_token']
            data=self._get('/wiki/v2/spaces/'+quote(task['space'],safe='')+'/nodes',params)
            for n in data.get('items',[]):
                state['queue'].append({'id':n['node_token'],'type':'wiki','parent':identifier})
            if data.get('has_more'):
                if not data.get('page_token'):
                    raise ValueError('Missing wiki page token')
                state['queue'].insert(0,dict(task,page_token=data['page_token']))
        else:
            supported=typ in ('docx','doc')
            if typ=='docx':
                data=self._get('/docx/v1/documents/'+quote(identifier,safe='')+'/raw_content')
                metadata=self._get('/docx/v1/documents/'+quote(identifier,safe='')).get('document',{})
                task['title']=metadata.get('title') or task.get('title')
            elif typ=='doc':
                data=self._get('/doc/v2/'+quote(identifier,safe='')+'/raw_content')
            elif typ=='docx_blocks':
                params={'page_size':500}
                if task.get('page_token'):
                    params['page_token']=task['page_token']
                data=self._get('/docx/v1/documents/'+quote(identifier,safe='')+'/blocks',params)
                record=task['record']
                for block in data.get('items',[]):
                    for kind in ('file','image','sheet','bitable'):
                        if block.get(kind):
                            record['attachments'].append({'type':kind,**block[kind]})
                if data.get('has_more'):
                    if not data.get('page_token'):
                        raise ValueError('Missing blocks page token')
                    state['queue'].insert(0,dict(task,page_token=data['page_token']))
                else:
                    records.append(record)
                return self._document_page(c,state,records)
            else:
                data={}
            records.append({'native_id':identifier,'kind':'document','title':task.get('title') or identifier,
                            'body':data.get('content',''),'url':task.get('url'),'occurred_at':None,'updated_at':None,
                            'attachments':[],'extra':{'platform_type':typ,'parent':task.get('parent')},
                            'missing_reasons':[] if supported else ['unsupported_document_type'], 'raw':data})
            if typ=='docx':
                record=records.pop()
                state['queue'].insert(0,{'id':identifier,'type':'docx_blocks','record':record})
        return self._document_page(c,state,records)

    def _document_page(self,c,state,records):
        state.setdefault('seen',[]).extend(r['native_id'] for r in records)
        complete=not state['queue']
        if complete and self.store:
            with self.store.db() as db:
                previous=db.execute("SELECT record FROM items WHERE source=? AND collection=? AND visibility='active'",
                                    (self.account,c['id'])).fetchall()
            for row in previous:
                record=json.loads(row['record'])
                if record['native_id'] not in state['seen']:
                    for key in ('id','source','collection','version','fetched_at'):
                        record.pop(key,None)
                    record.update(visibility='out_of_scope',missing_reasons=['no_longer_in_selected_scope'])
                    records.append(record)
        return Page(records,{} if complete else state,complete)

    def close(self):
        self.http.close()
