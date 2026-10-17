"""Connector regression cases carried from V4, using preview-local modules and synthetic HTTP/IMAP."""
import json
import httpx
import pytest
from pac.bus.store import Store
from pac.bus.connectors import HTTP, GitHub, Feishu, AccessDenied, RetryLater
from pac.bus.mail import QQ, imap_utf7, unutf7

@pytest.fixture
def bus(tmp_path):
    return Store(tmp_path/'bus')

def test_http_conditionals_limits_and_host_boundary(bus):
    calls=[]
    def handler(request):
        calls.append(request)
        if len(calls)==1:
            return httpx.Response(200,json=[{'id':1}],headers={'etag':'"one"','link':'<https://api.github.com/next>; rel="next"'})
        return httpx.Response(304)
    h=HTTP('https://api.github.com',store=bus,client=httpx.Client(transport=httpx.MockTransport(handler)))
    first=h.cached_get('/x')
    second=h.cached_get('/x')
    assert first==second and calls[-1].headers['if-none-match']=='"one"'
    with pytest.raises(ValueError):h.get('https://attacker.invalid/x')
    for status,headers,exception in [(401,{},AccessDenied),(429,{'retry-after':'90'},RetryLater),(503,{},RetryLater)]:
        h=HTTP('https://api.github.com',client=httpx.Client(transport=httpx.MockTransport(lambda req:httpx.Response(status,headers=headers))))
        with pytest.raises(exception):h.get('/x')

def test_github_pages_children_and_resume(bus):
    calls=[]
    def handler(request):
        calls.append(str(request.url))
        path=request.url.path
        if path.endswith('/readme'):
            return httpx.Response(404)
        if path.endswith('/issues'):
            page=request.url.params.get('page')
            return httpx.Response(200,json=[] if page else [{'number':1,'title':'issue','body':'中文','html_url':'https://github.com/a/b/issues/1'}],
                                  headers={} if page else {'link':'<https://api.github.com/repos/a/b/issues?page=2>; rel="next"'})
        if path.endswith('/comments'):
            return httpx.Response(200,json=[{'id':3,'url':'https://api.github.com/repos/a/b/issues/comments/3','body':'reply'}])
        if path.endswith('/commits'):return httpx.Response(200,json=[])
        return httpx.Response(200,json={'name':'b'})
    h=HTTP('https://api.github.com',client=httpx.Client(transport=httpx.MockTransport(handler)))
    reader=GitHub({}, {'token':'fake'},http=h)
    cursor={};records=[]
    for _ in range(10):
        page=reader.page({'id':'a/b'},cursor)
        records+=page.records;cursor=json.loads(json.dumps(page.cursor))
        if page.complete:break
    assert page.complete and any('page=2' in c for c in calls)
    assert any(r['body']=='reply' and r['thread']=='/repos/a/b/issues/1' for r in records)
    assert all('events' not in c for c in calls)

class FakeMail:
    def __init__(self):self.commands=[];self.validity=b'42';self.uids=b'1'
    def login(self,*args):return 'OK',[]
    def logout(self):return 'BYE',[]
    def select(self,name,readonly=False):
        assert readonly
        self.commands.append(('SELECT',name,readonly));return 'OK',[]
    def response(self,name):return name,[self.validity]
    def uid(self,command,*args):
        self.commands.append((command,*args))
        if command=='SEARCH':return 'OK',[self.uids]
        assert command=='FETCH'
        if 'BODYSTRUCTURE' in args[-1]:
            structure=b'(("TEXT" "PLAIN" ("CHARSET" "UTF-8") NIL NIL "8BIT" 6 1 NIL NIL)("APPLICATION" "PDF" ("NAME" "a.pdf") NIL NIL "BASE64" 100 NIL ("ATTACHMENT" ("FILENAME" "a.pdf"))) "MIXED")'
            headers=b'Subject: =?utf-8?b?5Lit5paH?=\r\nMessage-ID: <one>\r\nFrom: me@qq.com\r\n\r\n'
            return 'OK',[(b'1 (BODYSTRUCTURE '+structure+b' BODY[HEADER] {100}',headers),b')']
        assert args[-1]=='(BODY.PEEK[1])'
        return 'OK',[(b'1 (BODY[1] {6}','正文'.encode()),b')']

def test_qq_peek_only_attachments_metadata_dedupe_and_uid_change(bus):
    fake=FakeMail()
    reader=QQ({'email':'fake@qq.com'},{'authorization_code':'fake'},store=bus,account='qq',connection=fake)
    bus.configure('qq','qq','qq',{'email':'fake@qq.com'},[{'id':'INBOX'}],'qq')
    p=reader.page({'id':'INBOX'},{})
    assert p.records[0]['body']=='正文' and p.records[0]['title']=='中文'
    assert p.records[0]['attachments'][0]['name']=='a.pdf'
    bus.commit_page(bus.claim('qq'),p.records,p.cursor,True)
    second=reader.page({'id':'INBOX'},p.cursor)
    assert second.records==[]
    fake.validity=b'43'
    third=reader.page({'id':'INBOX'},p.cursor)
    assert any(r['visibility']=='superseded' for r in third.records if 'visibility' in r)
    assert any(r['native_id']=='43:1' for r in third.records)
    assert not any('STORE' in str(c) or 'SMTP' in str(c) or 'PEEK[2]' in str(c) for c in fake.commands)
    assert unutf7(imap_utf7('收件箱&A'))=='收件箱&A'

def test_feishu_modules_independent_and_unsupported_documents(bus):
    calls=[]
    def handler(request):
        calls.append(request)
        if request.url.path.endswith('/messages'):
            return httpx.Response(200,json={'code':0,'data':{'items':[{'message_id':'m1','create_time':'1700000000000','body':{'content':json.dumps({'text':'正文','file_key':'file','file_name':'附件'})}}]}})
        if request.url.path.endswith('/events'):
            return httpx.Response(200,json={'code':99991672})
        if request.url.path.endswith('/files'):
            return httpx.Response(200,json={'code':0,'data':{'files':[{'token':'sheet','type':'sheet','name':'表格'}]}})
        raise AssertionError(str(request.url))
    reader=Feishu({}, {'user_access_token':'fake'},http=HTTP('https://open.feishu.cn/open-apis',client=httpx.Client(transport=httpx.MockTransport(handler))))
    assert reader.diagnose({'id':'chat','module':'chat'})['status']=='ok'
    with pytest.raises(AccessDenied):reader.diagnose({'id':'calendar','module':'calendar'})
    p=reader.page({'id':'chat','module':'chat'},{})
    assert p.records[0]['attachments'][0]['file_name']=='附件'
    p=reader.page({'id':'folder','module':'folder'},{})
    p=reader.page({'id':'folder','module':'folder'},p.cursor)
    assert p.records[0]['missing_reasons']==['unsupported_document_type']
    assert all(r.method=='GET' for r in calls)

def test_feishu_documents_blocks_and_calendar_attendees_pagination(bus):
    paths=[]
    def handler(request):
        paths.append(request.url.path)
        path=request.url.path
        if path.endswith('/raw_content'):data={'content':'文档正文'}
        elif path.endswith('/documents/d1'):data={'document':{'title':'文档标题'}}
        elif path.endswith('/blocks'):
            if request.url.params.get('page_token'):
                data={'items':[{'file':{'token':'attachment','name':'a.pdf'}}]}
            else:data={'items':[{'image':{'token':'image'}}],'has_more':True,'page_token':'b2'}
        elif path.endswith('/events'):
            data={'items':[{'event_id':'e1','summary':'会议','start_time':{'timestamp':'1700000000','timezone':'Asia/Shanghai'},'recurrence':'FREQ=WEEKLY'}]}
        elif path.endswith('/attendees'):
            if request.url.params.get('page_token'):data={'items':[{'display_name':'B'}]}
            else:data={'items':[{'display_name':'A'}],'has_more':True,'page_token':'a2'}
        else:raise AssertionError(str(request.url))
        return httpx.Response(200,json={'code':0,'data':data})
    reader=Feishu({}, {'user_access_token':'fake'},http=HTTP('https://open.feishu.cn/open-apis',client=httpx.Client(transport=httpx.MockTransport(handler))))
    page=reader.page({'id':'d1','module':'docx'},{})
    assert not page.complete and not page.records
    page=reader.page({'id':'d1','module':'docx'},page.cursor)
    assert not page.complete
    page=reader.page({'id':'d1','module':'docx'},page.cursor)
    assert page.complete and len(page.records[0]['attachments'])==2
    assert page.records[0]['title']=='文档标题'
    page=reader.page({'id':'c1','module':'calendar'},{})
    assert not page.complete
    page=reader.page({'id':'c1','module':'calendar'},page.cursor)
    assert not page.complete
    page=reader.page({'id':'c1','module':'calendar'},page.cursor)
    assert page.complete and len(page.records[0]['extra']['attendees'])==2
    assert page.records[0]['extra']['start_time']['timezone']=='Asia/Shanghai'
    assert all('/download' not in p for p in paths)

def test_redirects_never_send_credentials_to_other_hosts():
    requests=[]
    def handler(request):
        requests.append(request)
        if request.url.path=='/first':return httpx.Response(301,headers={'location':'/second'})
        if request.url.path=='/second':return httpx.Response(200,json={'ok':True})
        return httpx.Response(302,headers={'location':'https://other.invalid/collect'})
    h=HTTP('https://api.github.com',{'Authorization':'Bearer fake'},client=httpx.Client(transport=httpx.MockTransport(handler)))
    assert h.get('/first')[0]=={'ok':True}
    with pytest.raises(ValueError):h.get('/escape')
    assert all(r.url.host=='api.github.com' for r in requests)

def test_mail_connection_abort_is_transient():
    import imaplib
    class Offline(FakeMail):
        def login(self,*args):raise imaplib.IMAP4.abort('offline')
    with pytest.raises(RetryLater):QQ({'email':'a@qq.com'},{'authorization_code':'fake'},connection=Offline())

def test_bodystructure_literal_is_not_mistaken_for_header():
    class LiteralMail(FakeMail):
        def uid(self,command,*args):
            if command=='FETCH' and 'BODYSTRUCTURE' in args[-1]:
                return 'OK',[
                    (b'1 (BODYSTRUCTURE ("TEXT" "PLAIN" ("CHARSET" {5}', b'UTF-8'),
                    (b') NIL NIL "8BIT" 6 1 NIL NIL) BODY[HEADER] {22}', b'Subject: test\r\n\r\n'),
                    b')']
            return super().uid(command,*args)
    reader=QQ({'email':'test@qq.com'},{'authorization_code':'fake'},connection=LiteralMail())
    record=reader.read('1','42','INBOX')
    assert record['title']=='test'
    assert record['body']=='正文'
    assert record['raw']['headers']=='Subject: test\r\n\r\n'
