"""QQ IMAPS reader: EXAMINE and BODY.PEEK; never STORE, EXPUNGE or SMTP."""
import base64
import copy
from datetime import datetime, timezone, timedelta
from email import policy
from email.parser import BytesParser
from email.utils import parsedate_to_datetime
import html
import imaplib
import quopri
import re

from .connectors import AccessDenied, Page, RetryLater
from .store import dumps


def imap_utf7(text):
    result=[]
    run=[]
    def flush():
        if run:
            result.append('&'+base64.b64encode(''.join(run).encode('utf-16-be')).decode().rstrip('=').replace('/',',')+'-')
            run.clear()
    for char in text:
        if ' '<=char<='~':
            flush()
            result.append('&-' if char=='&' else char)
        else:
            run.append(char)
    flush()
    return ''.join(result)


def unutf7(text):
    def sub(m):
        if not m[1]:
            return '&'
        s=m[1].replace(',','/')
        return base64.b64decode(s+'='*((-len(s))%4)).decode('utf-16-be')
    return re.sub(r'&([^-]*)-',sub,text)


def sexp(data):
    """Parse IMAP BODYSTRUCTURE lists including quoted strings and literals."""
    pos=0
    def parse():
        nonlocal pos
        while pos<len(data) and data[pos:pos+1].isspace():
            pos+=1
        if pos>=len(data):
            raise ValueError('Incomplete BODYSTRUCTURE')
        if data[pos]==40:
            pos+=1
            result=[]
            while True:
                while pos<len(data) and data[pos:pos+1].isspace():
                    pos+=1
                if pos>=len(data):
                    raise ValueError('Unclosed BODYSTRUCTURE')
                if data[pos]==41:
                    pos+=1
                    return result
                result.append(parse())
        if data[pos]==34:
            pos+=1
            result=bytearray()
            while pos<len(data) and data[pos]!=34:
                if data[pos]==92:
                    pos+=1
                result.append(data[pos])
                pos+=1
            pos+=1
            return result.decode('utf-8',errors='replace')
        if data[pos]==123:
            end=data.index(b'}',pos)
            size=int(data[pos+1:end])
            pos=end+3
            result=data[pos:pos+size]
            pos+=size
            return result.decode('utf-8',errors='replace')
        start=pos
        while pos<len(data) and data[pos] not in b' ()\r\n':
            pos+=1
        token=data[start:pos].decode('ascii')
        return None if token.upper()=='NIL' else token
    return parse()


def parts(structure, prefix=''):
    bodies=[]
    attachments=[]
    if not structure:
        return bodies,attachments
    if isinstance(structure[0],list):
        for index,child in enumerate(structure):
            if not isinstance(child,list):
                break
            b,a=parts(child,(prefix+'.' if prefix else '')+str(index+1))
            bodies.extend(b)
            attachments.extend(a)
    else:
        typ=str(structure[0]).lower()
        subtype=str(structure[1]).lower()
        params=structure[2] or []
        params={str(params[i]).lower():params[i+1] for i in range(0,len(params)-1,2)}
        disposition_index=9 if typ=='text' else 11 if typ=='message' and subtype=='rfc822' else 8
        disposition=structure[disposition_index] if len(structure)>disposition_index else None
        disp_params=disposition[1] if isinstance(disposition,list) and len(disposition)>1 and disposition[1] else []
        disp_params={str(disp_params[i]).lower():disp_params[i+1] for i in range(0,len(disp_params)-1,2)}
        part={'section':prefix or '1','mime_type':typ+'/'+subtype,'encoding':structure[5],
              'size':int(structure[6]),'charset':params.get('charset','utf-8'),
              'name':disp_params.get('filename') or params.get('name')}
        if typ=='text' and subtype in ('plain','html') and not part['name'] and not (
                isinstance(disposition,list) and str(disposition[0]).lower()=='attachment'):
            bodies.append(part)
        else:
            attachments.append(part)
    return bodies,attachments


class QQ:
    def __init__(self,config,credential,store=None,account='',connection=None,**kwargs):
        self.config=config
        self.store=store
        self.account=account
        self.mail=connection or imaplib.IMAP4_SSL('imap.qq.com',993,timeout=30)
        try:
            self.mail.login(config['email'],credential['authorization_code'])
        except imaplib.IMAP4.abort as exc:
            self.close()
            raise RetryLater() from exc
        except imaplib.IMAP4.error as exc:
            self.close()
            raise AccessDenied('mail_authorization_required') from exc

    def select(self,c):
        name='"'+imap_utf7(c['id']).replace('\\','\\\\').replace('"','\\"')+'"'
        status,_=self.mail.select(name,readonly=True)
        if status!='OK':
            raise AccessDenied('mail_folder_unavailable')
        _,data=self.mail.response('UIDVALIDITY')
        if not data or not data[0]:
            raise ValueError('Server omitted UIDVALIDITY')
        return data[0].decode()

    def diagnose(self,c):
        return {'status':'ok','uidvalidity':self.select(c),'read_only':True}

    def discover(self):
        status,data=self.mail.list()
        if status!='OK':
            raise AccessDenied('mail_folders_unavailable')
        folders=[]
        for line in data:
            m=re.match(rb'\(.*?\) (?:"(?:[^"\\]|\\.)*"|NIL) (.*)',line)
            if m:
                raw=m[1].decode('ascii').strip('"').replace('\\"','"').replace('\\\\','\\')
                folders.append({'id':unutf7(raw)})
        return {'collections':folders}

    @staticmethod
    def literal(data):
        return b''.join(row[1] for row in data if isinstance(row,tuple))

    def get_by_id(self,c,native_id):
        validity=self.select(c)
        old,uid=native_id.split(':',1)
        if old!=validity:
            return None
        return self.read(uid,validity,c['id'])

    def read(self,uid,validity,folder=None):
        status,data=self.mail.uid('FETCH',uid,'(BODYSTRUCTURE BODY.PEEK[HEADER])')
        if status!='OK':
            raise RetryLater()
        if not any(isinstance(row,tuple) for row in data):
            return None
        # imaplib splits EVERY IMAP literal into a tuple, including MIME parameter
        # strings inside BODYSTRUCTURE. Preserve them when reconstructing the grammar;
        # only the literal tagged BODY[HEADER] is the message header.
        header=b''
        chunks=[]
        for row in data:
            if isinstance(row,tuple):
                prefix,literal=row
                chunks.append(prefix+b'\r\n'+literal)
                if re.search(rb'BODY\[HEADER\]\s+\{\d+\}$',prefix,re.I):
                    header=literal
            elif row:
                chunks.append(row)
        envelope=b' '.join(chunks)
        match=re.search(rb'BODYSTRUCTURE\s+',envelope,re.I)
        if not match:
            raise ValueError('Server omitted BODYSTRUCTURE')
        structure=sexp(envelope[match.end():])
        bodies,attachments=parts(structure)
        msg=BytesParser(policy=policy.default).parsebytes(header)
        text=[]
        missing=[]
        # Multipart alternative: prefer plain text; no binary attachment part is fetched.
        selected=[p for p in bodies if p['mime_type']=='text/plain'] or bodies
        for part in selected:
            if part['size']>2_000_000:
                missing.append('body_part_exceeds_2mb')
                continue
            status,data=self.mail.uid('FETCH',uid,'(BODY.PEEK['+part['section']+'])')
            if status!='OK':
                raise RetryLater()
            payload=self.literal(data)
            encoding=str(part['encoding']).lower()
            if encoding=='base64':
                payload=base64.b64decode(payload)
            elif encoding=='quoted-printable':
                payload=quopri.decodestring(payload)
            try:
                body=payload.decode(part['charset'],errors='replace')
            except LookupError:
                body=payload.decode('utf-8',errors='replace')
                missing.append('unknown_charset')
            if part['mime_type']=='text/html':
                body=re.sub(r'(?is)<(script|style).*?</\1>','',body)
                body=html.unescape(re.sub(r'<[^>]+>',' ',body))
            text.append(body)
        refs=re.findall(r'<[^>]+>',str(msg.get('References','')))
        reply=str(msg.get('In-Reply-To',''))
        message_id=str(msg.get('Message-ID',''))
        date=None
        try:
            parsed=parsedate_to_datetime(str(msg.get('Date','')))
            if parsed.tzinfo:
                date=parsed.astimezone(timezone.utc).isoformat()
        except (ValueError,TypeError,OverflowError):
            pass
        return {'native_id':validity+':'+str(uid),'kind':'email','title':str(msg.get('Subject','')),
                'body':'\n'.join(text),'author':str(msg.get('From','')),'occurred_at':date,'updated_at':None,
                'thread':refs[0] if refs else reply or message_id or dumps([folder,validity,str(uid)]),'url':None,
                'attachments':attachments,'missing_reasons':missing,
                'extra':{'message_id':message_id or None,'references':refs,'in_reply_to':reply or None,
                         'to':str(msg.get('To','')),'cc':str(msg.get('Cc','')),'original_date':str(msg.get('Date',''))},
                'raw':{'headers':header.decode('utf-8',errors='replace'),'bodystructure':structure}}

    def page(self,c,cursor):
        validity=self.select(c)
        state=copy.deepcopy(cursor)
        records=[]
        if state.get('uidvalidity') and state['uidvalidity']!=validity:
            # Old UID namespace is obsolete; never reinterpret old UIDs as new mail.
            if self.store:
                with self.store.db() as db:
                    old=db.execute('SELECT record FROM items WHERE source=? AND collection=? AND visibility=\'active\'',
                                   (self.account,c['id'])).fetchall()
                for row in old:
                    r=self.clean_record(row[0])
                    r.update(visibility='superseded',missing_reasons=['uidvalidity_changed'])
                    records.append(r)
            state={}
        if 'pending' not in state:
            since=datetime.now(timezone.utc)-timedelta(days=90)
            month=('Jan','Feb','Mar','Apr','May','Jun','Jul','Aug','Sep','Oct','Nov','Dec')[since.month-1]
            date=f'{since.day:02d}-{month}-{since.year}'
            # Read complete UID set on each poll; fetching only unseen immutable messages is cheap.
            status,data=self.mail.uid('SEARCH',None,'SINCE',date)
            if status!='OK':
                raise RetryLater()
            uids=[int(n) for n in (data[0] or b'').split()]
            known=set(state.get('known',[]))
            pending=[u for u in uids if u not in known]
            if time.time()-state.get('reconciled',0)>86400 and self.store:
                # ALL is authoritative for removals, SINCE alone cannot establish deletion.
                status,all_data=self.mail.uid('SEARCH',None,'ALL')
                if status!='OK':
                    raise RetryLater()
                all_uids={int(n) for n in (all_data[0] or b'').split()}
                with self.store.db() as db:
                    rows=db.execute("SELECT record FROM items WHERE source=? AND collection=? AND visibility='active'",
                                    (self.account,c['id'])).fetchall()
                for row in rows:
                    r=self.clean_record(row[0])
                    old_valid,uid=r['native_id'].split(':',1)
                    if old_valid==validity and int(uid) not in all_uids:
                        r['visibility']='deleted'
                        records.append(r)
                state['reconciled']=time.time()
            state.update(uidvalidity=validity,pending=pending,cycle_uids=uids)
        batch=state['pending'][:20]
        for uid in batch:
            r=self.read(str(uid),validity,c['id'])
            if r:
                records.append(r)
        state['pending']=state['pending'][len(batch):]
        complete=not state['pending']
        if complete:
            state['known']=state.pop('cycle_uids')
            state.pop('pending')
        return Page(records,state,complete)

    @staticmethod
    def clean_record(text):
        import json
        r=json.loads(text)
        for key in ('id','source','collection','version','fetched_at'):
            r.pop(key,None)
        return r

    def close(self):
        try:
            self.mail.logout()
        except (OSError,imaplib.IMAP4.error):
            pass


import time
