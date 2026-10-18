"""Owner-only source setup. Credentials are never returned or written to config."""
import json
import os
import re
import uuid
from pathlib import Path
from .bus.connectors import WindowsVault
from .bus.diagnostics import diagnose
from .store import SECRET, encode

class Sources:
    def __init__(self, profile): self.profile=profile;self.bus=profile.bus
    def configure(self, kind, label, ranges, credential, email='', module='docx'):
        if kind == 'localdir':
            # 用户显式选择的本地知识库目录：只读、有界、不跟随隐藏目录。
            chosen = Path(str(ranges or '')).expanduser()
            # Judge what the owner typed *before* resolving it: resolve() would
            # silently anchor a relative path to whatever directory the server
            # happens to run in, authorizing a folder nobody chose.
            if not chosen.is_absolute():
                raise ValueError('请填写一个存在的本地文件夹的完整路径')
            root = chosen.resolve()
            if not root.is_dir():
                raise ValueError('请填写一个存在的本地文件夹的完整路径')
            identifier = 'local-' + uuid.uuid4().hex[:12]
            self.bus.configure(identifier, 'localdir', label.strip() or '本地知识库',
                               {'root': str(root)}, [{'id': 'markdown', 'interval_seconds': 3600}], None)
            return {'source': identifier, 'status': 'configured_local_readonly',
                    'agent_access': 'none_until_granted'}
        if kind not in ('github','qq','feishu'): raise ValueError('请选择 GitHub、QQ 邮箱或飞书')
        ids=[x.strip() for x in re.split('[,，\n]',ranges) if x.strip()]
        if not ids or len(ids)>100: raise ValueError('请填写 1 至 100 个明确范围')
        config={}; cols=[]
        for value in ids:
            if kind=='github':
                value=re.sub(r'^https://github.com/','',value).rstrip('/')
                if not re.fullmatch(r'[\w.-]+/[\w.-]+',value): raise ValueError('GitHub 请填写 仓库拥有者/仓库名，或完整仓库网址')
            if kind=='feishu' and module not in ('docx','folder','wiki','calendar','chat'): raise ValueError('飞书模块无效')
            cols.append({'id':value,'interval_seconds':300 if kind=='qq' or module in ('chat','calendar') else 900,**({'module':module} if kind=='feishu' else {})})
        required={'github':('token',),'qq':('authorization_code',),'feishu':('app_id','app_secret')}[kind]
        if kind=='feishu' and credential.get('user_access_token'): required=('user_access_token',)
        if any(not isinstance(credential.get(k),str) or not credential[k].strip() for k in required): raise ValueError('请在本地填写完整授权信息')
        if kind=='qq':
            if not re.fullmatch(r'[^\s@]+@(qq|foxmail)\.com',email,re.I): raise ValueError('请填写完整 QQ 或 foxmail 邮箱地址')
            config={'email':email}
        identifier=kind+'-'+uuid.uuid4().hex[:12]
        WindowsVault().put(identifier,{k:credential[k].strip() for k in required})
        self.bus.configure(identifier,kind,label.strip() or kind,config,cols,identifier)
        return {'source':identifier,'status':'configured_not_verified','agent_access':'none_until_granted'}

    def import_content(self, label, text, filename='content.txt'):
        if not isinstance(text,str) or len(text)>40000: raise ValueError('每次导入最多 4 万字符')
        if SECRET.search(text): raise ValueError('疑似包含凭据，请移除后导入')
        if filename.lower().endswith('.json'):
            records=json.loads(text)
            if not isinstance(records,list) or not records or len(records)>100: raise ValueError('JSON 需要 1 至 100 条记录的数组')
            for r in records:
                if not isinstance(r,dict) or set(r)-{'native_id','title','body','url'} or not all(isinstance(r.get(k),str) for k in ('native_id','body')): raise ValueError('JSON 每条需要 native_id、body，可选 title、url')
        elif filename.lower().endswith(('.txt','.md')):
            if not text.strip(): raise ValueError('导入内容不能为空')
            records=[{'native_id':'document','title':label or filename,'body':text}]
        else: raise ValueError('支持 UTF-8 的 txt、md 或规定格式 JSON')
        identifier='import-'+uuid.uuid4().hex[:12]
        self.bus.configure(identifier,'imported',label or '导入内容',{'records':records},[{'id':'content','interval_seconds':86400}])
        from .bus.worker import step
        while True:
            r=step(self.bus,source=identifier)
            if not r.get('worked') or r.get('complete') or r.get('status'): break
        return {'source':identifier,'mode':'imported_content','account_connected':False,'result':r}

    def grant(self, client, source, collection, enabled=True):
        if not any(x['id']==client and not x['revoked'] for x in self.profile.clients()): raise ValueError('请先连接一个有效的 AI')
        if enabled:self.bus.grant(client,source,collection,['read','search','changes'])
        else:self.bus.revoke(client,source,collection)
        with self.profile.db() as db:
            self.profile._config_audit(db,'source:grant' if enabled else 'source:revoke',
                                       source,encode({'client':client,'collection':collection}))
        return {'status':'granted' if enabled else 'revoked'}

    def diagnose(self, source): return diagnose(self.bus,source)
    def schedule(self, source):
        with self.bus.db() as db:
            if not db.execute('SELECT 1 FROM sources WHERE id=?',(source,)).fetchone():raise ValueError('来源不存在')
            db.execute("UPDATE collections SET status='pending' WHERE source=? AND status='blocked'",(source,))
            db.execute('UPDATE jobs SET due=0 WHERE source=?',(source,))
        return {'status':'scheduled_not_completed'}
