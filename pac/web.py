from __future__ import annotations

import secrets
import sqlite3
import time
from pathlib import Path
from fastapi import FastAPI, Request, HTTPException
from fastapi.responses import FileResponse, JSONResponse
from .profile import Store
from .store import Denied, PROFILE_KEYS, uid
from .service import Service
from .sources import Sources
from .context import ContextService
from .decision import DecisionService
from . import transfer
from starlette.concurrency import run_in_threadpool
from . import connections

#: Requests are capped before JSON parsing. Importing a large Markdown file is the
#: one owner action that legitimately needs more room than this small default.
BODY_LIMIT = 262_144
IMPORT_BODY_LIMIT = 1_048_576
LARGE_BODY_PATHS = ('/api/action/import-preview',)


def create_app(root, login_secret, port=8798, test_mode=False, launch_ticket=None):
    store = Store(root)
    context = ContextService(store)
    decisions = DecisionService(store)
    connections.reconcile_user_clients(store, root, (Path(root)/'test-client-home') if test_mode else None)
    app = FastAPI(title='PersonalAIContext Private Preview', docs_url=None, redoc_url=None, openapi_url=None)
    sessions, previews = {}, {}
    service=Service(root)
    sources=Sources(store)
    origin = f'http://127.0.0.1:{port}'
    ticket_expires = time.monotonic() + 120

    def project_folders():
        """Every registered project folder, used to spot a shadowing config."""
        return [locator['path'] for project in store.projects()
                for locator in project['locators']]

    def verification_for(client, folders):
        """The three-state answer for one connection, incl. same-name configs.

        `verification` never reads a credential and never judges the AI's
        answer; it only says whether a read arrived after this round started.
        """
        return connections.verification(
            client, connections.same_name_configs(client['name'], folders))

    @app.middleware('http')
    async def guard(request: Request, call_next):
        if request.headers.get('host') != f'127.0.0.1:{port}':
            return JSONResponse({'error': 'Host 不匹配'}, 403)
        supplied_origin = request.headers.get('origin')
        if supplied_origin and supplied_origin != origin:
            return JSONResponse({'error': '拒绝跨站访问'}, 403)
        if request.method not in ('GET', 'HEAD'):
            if (supplied_origin != origin and not (request.url.path.startswith('/agent/') and supplied_origin is None)) or request.headers.get('content-type', '').split(';')[0] != 'application/json':
                return JSONResponse({'error': '需要同源 JSON 请求'}, 403)
            # Bound bodies before JSON parsing, including chunked requests.
            limit = (IMPORT_BODY_LIMIT if request.url.path in LARGE_BODY_PATHS
                     else BODY_LIMIT)
            size, chunks = 0, []
            async for chunk in request.stream():
                size += len(chunk)
                if size > limit:
                    return JSONResponse(
                        {'error': f'这次提交的内容太大（超过 {limit // 1024} KB）。'
                                  '请把文件拆成几个较小的文件再导入'}, 413)
                chunks.append(chunk)
            request._body = b''.join(chunks)
        response = await call_next(request)
        response.headers['Cache-Control'] = 'no-store'
        response.headers['X-Content-Type-Options'] = 'nosniff'
        response.headers['Referrer-Policy'] = 'no-referrer'
        response.headers['Content-Security-Policy'] = "default-src 'self'; script-src 'self'; style-src 'self'; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'"
        return response

    def auth(request):
        key = request.cookies.get('pac_preview')
        session = sessions.get(key)
        if not session or session['expires'] < time.time():
            sessions.pop(key, None)
            raise HTTPException(401, '登录已失效。请关闭启动窗口后重新打开 Start.cmd，或使用备用登录。')
        if request.method != 'GET' and not secrets.compare_digest(request.headers.get('x-csrf-token', ''), session['csrf']):
            raise HTTPException(403, '会话校验失败，请刷新')
        return session

    @app.exception_handler(ValueError)
    async def bad_value(request, exc):
        return JSONResponse({'error': str(exc)}, 400)

    @app.exception_handler(Denied)
    async def denied(request, exc):
        return JSONResponse({'error': str(exc)}, 403)

    @app.exception_handler(KeyError)
    @app.exception_handler(TypeError)
    async def bad_input(request, exc):
        return JSONResponse({'error': '输入格式不完整，请检查表单'}, 400)

    @app.exception_handler(sqlite3.IntegrityError)
    async def conflict(request, exc):
        # Two writers raced for the same fact key; the loser must be told, not 500.
        return JSONResponse({'error': '这条刚刚被别处改过，请刷新后再试一次'}, 409)

    @app.exception_handler(Exception)
    async def unexpected(request, exc):
        # Return JSON so the page can say something useful, instead of the browser
        # reporting an unparseable body. The message must not promise that nothing
        # was written: a failure part-way through a batch can leave earlier rows
        # saved, and claiming otherwise is exactly the kind of false success the
        # product is supposed to avoid.
        return JSONResponse(
            {'error': f'这一步出错了（{type(exc).__name__}）。'
                      '请刷新页面查看当前实际状态，再决定是否重试；'
                      '如果一直失败，请把这一步告诉开发者。'}, 500)

    @app.get('/')
    def page():
        return FileResponse(Path(__file__).parent / 'static' / 'index.html')

    @app.get('/app.js')
    def script():
        return FileResponse(Path(__file__).parent / 'static' / 'app.js', media_type='application/javascript')

    @app.get('/style.css')
    def style():
        return FileResponse(Path(__file__).parent / 'static' / 'style.css', media_type='text/css')

    @app.post('/api/login')
    async def login(request: Request):
        nonlocal launch_ticket
        data = await request.json()
        if 'ticket' in data:
            if not launch_ticket or time.monotonic() > ticket_expires or not secrets.compare_digest(str(data['ticket']), launch_ticket):
                raise HTTPException(401, '启动登录已过期或已使用。请使用下方备用登录，或重新启动。')
            launch_ticket = None
        elif not secrets.compare_digest(str(data.get('secret', '')).strip(), login_secret):
            raise HTTPException(401, '文件不正确。请选择当前启动窗口指出的 admin-login.key，不是项目文件或资料文档。')
        for k in list(sessions):
            if sessions[k]['expires'] < time.time():
                sessions.pop(k)
        identifier, csrf = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
        sessions[identifier] = {'csrf': csrf, 'expires': time.time() + 8 * 3600}
        response = JSONResponse({'csrf': csrf})
        response.set_cookie('pac_preview', identifier, httponly=True, samesite='strict', max_age=8 * 3600)
        return response

    @app.get('/api/session')
    def session(request: Request):
        """Session probe. Answers rather than erroring: the page asks this on every
        load, and a 401 here would fill the console of every not-yet-logged-in user."""
        try:
            return {'authenticated': True, 'csrf': auth(request)['csrf']}
        except HTTPException:
            return {'authenticated': False, 'csrf': None}

    @app.post('/api/logout')
    def logout(request: Request):
        auth(request)
        sessions.pop(request.cookies.get('pac_preview'), None)
        response = JSONResponse({'status': 'logged_out'})
        response.delete_cookie('pac_preview')
        return response

    @app.get('/api/state')
    def state(request: Request):
        auth(request)
        from . import buildinfo
        clients = store.clients()
        folders = project_folders()
        for client in clients:
            # A connection the owner is about to re-check: is it "本轮收到读取",
            # "配置已写入" or "还未读"? The label and hints are computed here so
            # the page and the tests read the same words.
            client['verification'] = verification_for(client, folders)
        data = {'projects': store.projects(), 'clients': clients, 'pending': store.pending(),
                'test_mode': test_mode, 'rules': store.rules(),
                'sources': store.bus.admin_status(),
                'build': buildinfo.build_info(
                    store, test_mode,
                    'isolated_test_directory' if test_mode else 'standard_local_directory')}
        return data

    @app.get('/api/memory')
    def memory(request: Request, scope: str = 'profile', history: bool = False):
        auth(request)
        return store.memory(None, scope, history=history, max_chars=48000)

    @app.post('/agent/{method}')
    async def agent_call(method: str, request: Request):
        authorization=request.headers.get('authorization','')
        if not authorization.startswith('Bearer '):
            return JSONResponse({'error': 'Agent credential required',
                                 'code': 'UNAUTHORIZED'}, 401)
        try:
            return await run_in_threadpool(service.call,authorization[7:],method,await request.json())
        except Exception as exc:
            from .errors import code_for
            status, code = code_for(exc)
            return JSONResponse({'error': str(exc), 'code': code}, status)

    @app.get('/api/profile')
    def profile(request: Request, history: bool=False):
        auth(request)
        return store.profile(None,48000,history)

    @app.get('/api/export')
    def export(request: Request, statistics: bool = False):
        auth(request)
        return store.export(statistics)

    @app.get('/api/audit')
    def audit(request: Request):
        """Owner-only operation history: agent calls and config changes.

        Metadata only - neither list contains memory content, evidence or
        credentials, by construction of the two tables they read.
        """
        auth(request)
        return {'access': store.access_log(200), 'config': store.config_audit(200)}

    @app.get('/api/access')
    def access_overview(request: Request):
        """Owner-only: clients with policies, denies and source grants."""
        auth(request)
        return store.access_overview()

    @app.get('/api/context')
    def context_list(request: Request, query: str = '', category: str = '', tag: str = '',
                     kind: str = '', sort: str = 'updated', history: bool = False,
                     limit: int = 500, offset: int = 0):
        auth(request)
        return context.list_entries(query=query, category=category or None, tag=tag or None,
                                    kind=kind or None, sort=sort, include_history=history,
                                    limit=max(1, min(limit, 1000)), offset=max(0, offset))

    @app.get('/api/overview')
    def overview(request: Request):
        auth(request)
        return context.overview()

    @app.get('/api/decisions')
    def decision_list(request: Request):
        auth(request)
        return decisions.list()

    @app.get('/api/decisions/{identifier}/candidates')
    def decision_candidates(identifier: str, request: Request, query: str = ''):
        auth(request)
        return decisions.candidates(identifier, query)

    @app.get('/api/context/categories')
    def categories(request: Request):
        auth(request)
        return {'categories': context.categories(counts=True), 'tags': context.tags()}

    @app.get('/api/context/imports')
    def imports(request: Request):
        auth(request)
        return {'imports': context.import_history()}

    @app.post('/api/action/{action}')
    async def action(action: str, request: Request):
        auth(request)
        data = await request.json()
        if action == 'decision-create':
            return decisions.create(data['question'])
        if action == 'decision-preview':
            return await run_in_threadpool(decisions.preview, data['id'], data['items'],
                                           data['mode'], data.get('client_id'))
        if action == 'decision-release':
            return await run_in_threadpool(decisions.release, data['id'], data['items'],
                                           data['mode'], data['sha256'], data.get('client_id'))
        if action == 'decision-revoke':
            return decisions.revoke(data['id'], data['share_id'])
        if action == 'decision-record':
            return decisions.record(data['id'], data['kind'], data['content'],
                                    data.get('source_label'))
        if action == 'decision-delete':
            return decisions.delete(data['id'])
        if action == 'block': return store.block(data.get('category'),data.get('keyword'))
        if action == 'unblock':
            return store.unblock(data['id'])
        if action == 'entry-deny': return store.set_entry_deny(data['client'],data['id'])
        if action == 'entry-allow': return store.clear_entry_deny(data['client'],data['id'])
        if action == 'access-preview': return store.preview(data['client'])
        if action == 'client-policy-update':
            return store.update_client_policy(data['client'], data.get('can_write', True),
                                              data['categories'])
        if action == 'collection-prompt':
            from .collection import manual_prompt, scheduled_prompt
            mode = data.get('mode', 'manual')
            client = data.get('client', 'generic')
            window = data.get('window_hours', 24)
            if mode not in ('manual', 'scheduled'):
                raise ValueError('采集方式无效')
            if client not in ('codex', 'claude-code', 'generic'):
                raise ValueError('AI 类型无效')
            if not isinstance(window, int) or not 1 <= window <= 720:
                raise ValueError('回顾窗口必须是 1 至 720 小时')
            prompt = (scheduled_prompt(client=client, window_hours=window)
                      if mode == 'scheduled' else manual_prompt(client=client))
            return {'prompt': prompt, 'mode': mode, 'client': client}
        if action == 'memory-report-import':
            text = data.get('text')
            if not isinstance(text, str) or not text.strip():
                raise ValueError('请粘贴 AI 返回的报告')
            return store.queue_memory_report(text, source_label='页面导入的记忆报告')
        if action == 'context-create':
            return await run_in_threadpool(
                context.create, data['content'],
                category=data.get('category'), title=data.get('title') or '',
                tags=data.get('tags'), evidence=data.get('evidence'))
        if action == 'context-update':
            return await run_in_threadpool(
                context.update, data['id'], content=data.get('content'),
                title=data.get('title'), category=data.get('category'),
                tags=data.get('tags'), expected_version=data.get('expected_version'))
        if action == 'context-delete':
            return await run_in_threadpool(context.delete, data['id'])
        if action == 'context-conflict':
            resolved = context._resolve_category(data.get('category'))
            current = context.conflict_for(resolved)
            return {'category': resolved, 'category_name': context.category_name(resolved),
                    'is_fact': resolved in PROFILE_KEYS,
                    'replaces': None if not current else {'id': current['id'], 'title': current['title'],
                                                          'content': current['content']}}
        if action == 'category-add':
            return {'id': context.add_category(data['name'])}
        if action == 'category-rename':
            return context.rename_category(data['id'], data['name'])
        if action == 'category-delete':
            return context.delete_category(data['id'])
        if action == 'import-preview':
            return await run_in_threadpool(context.preview_import, data['filename'], data['text'])
        if action == 'import-apply':
            return await run_in_threadpool(context.apply_import, data['token'], data['decisions'])
        if action == 'export-build':
            return await run_in_threadpool(
                context.build_export, ids=data.get('ids'), categories=data.get('categories'),
                mode=data.get('mode', 'ai'), fmt=data.get('format', 'md'),
                include_history=bool(data.get('history')))
        if action == 'source-configure': return await run_in_threadpool(sources.configure,**data)
        if action == 'source-import': return await run_in_threadpool(sources.import_content,**data)
        if action == 'source-grant': return sources.grant(**data)
        if action == 'source-diagnose': return await run_in_threadpool(sources.diagnose,data['source'])
        if action == 'source-sync': return sources.schedule(data['source'])
        if action == 'source-authorize':
            from .bus.connectors import WindowsVault
            # Owner supplies credential locally after migration; never return it.
            with store.bus.db() as db:
                if not db.execute('SELECT 1 FROM sources WHERE id=?',(data['source'],)).fetchone(): raise ValueError('来源不存在')
            WindowsVault().put(data['source'],data['credential'])
            with store.bus.db() as db: db.execute('UPDATE sources SET credential_ref=? WHERE id=?',(data['source'],data['source']))
            return {'status':'authorized_not_diagnosed'}
        if action == 'backup': return await run_in_threadpool(transfer.backup,store,data['path'])
        if action == 'restore': return await run_in_threadpool(transfer.restore,data['archive'],data['destination'])
        if action == 'migration-preview': return transfer.migration_preview(data['path'])
        if action == 'migration-apply': return await run_in_threadpool(transfer.migrate_sources,store,data['path'],data['sources'])
        if action in ('project', 'associate', 'locate') and not Path(data['path']).is_dir():
            raise ValueError('此目录不存在，请选择电脑上已有的项目文件夹')
        if action == 'project':
            return {'id': store.create_project(data['name'], data['path'], data.get('remote'))}
        if action == 'associate':
            store.associate(data['project'], data['path'], data.get('remote'))
        elif action == 'archive':
            store.archive(data['project'])
        elif action == 'locate':
            return store.locate(data['path'])
        elif action == 'save':
            return store.save(None, data['scope'], data['entries'], data['idempotency_key'], data.get('expected_revision'))
        elif action == 'delete':
            store.delete(data['id'])
        elif action == 'review':
            return store.review(data['id'], data['revision'], data['accept'])
        elif action == 'revoke':
            store.revoke(data['id'])
        elif action == 'connect-preview':
            if test_mode: (Path(root)/'test-client-home').mkdir(exist_ok=True)
            project = data.get('project') or None
            if project:
                located = store.locate(data['path'])
                if located != {'status': 'matched', 'project_ids': [project]}:
                    raise ValueError('目录尚未唯一关联到所选项目，请先建立或关联目录')
            elif any(c['name'] == data['client'] and c['project'] is None and not c['revoked'] for c in store.clients()):
                raise ValueError('这个 AI 已连接。请先关闭原连接，再重新连接。')
            client_id, token = uid(), 'pcp_' + secrets.token_urlsafe(32)
            preview = connections.plan(root, data['client'], data.get('path'), client_id,user_level=not project,home=(Path(root)/'test-client-home') if test_mode else None)
            identifier = secrets.token_urlsafe(20)
            previews[identifier] = {'plan': preview, 'token': token, 'project': project,
                                    'profile': bool(data.get('profile', False)),
                                    'can_write': data.get('can_write', True), 'categories': data.get('categories')}
            return preview | {'preview_id': identifier}
        elif action == 'connect-apply':
            pending = previews.pop(data['preview_id'], None)
            if not pending:
                raise ValueError('请重新生成配置预览')
            preview, token = pending['plan'], pending['token']
            if pending['project']:
                if pending['profile']:
                    # A project AI with profile access honours the requested
                    # policy; the legacy path below would leave it policy-less
                    # and `_policy` would treat it as fully trusted.
                    connection = store.connect_user(preview['client'], pending['can_write'],
                                                    pending['categories'],
                                                    project=pending['project'],
                                                    identifier=preview['client_id'], token=token)
                else:
                    connection = store.connect(preview['client'],pending['project'],pending['profile'],identifier=preview['client_id'],token=token)
            else:
                connection = store.connect_user(preview['client'],pending['can_write'],pending['categories'],identifier=preview['client_id'],token=token)
            credential = Path(root) / 'credentials' / (connection['id'] + '.key')
            try:
                connections.atomic_write(credential, token)
                result = connections.apply(root, preview)
            except Exception:
                store.revoke(connection['id'])
                credential.unlink(missing_ok=True)
                raise
            # The file is on disk - only now record this round's start, so a
            # read from an earlier connection can never be mistaken for a
            # successful test of what was just written. The start itself is the
            # instant `apply` swapped the file in (`written_at`), stamped inside
            # the write and *before* the swap, not this save: a client can read
            # the new config milliseconds after the swap - sometimes before
            # `apply` even returns - and dating the round from here, or from
            # just after the write, would drop that read from the round it
            # belongs to. Recording it is a separate step: if it fails the
            # config is still written, so the connection must not be revoked.
            # `written_at` is required: falling back to "now" here would date the
            # round from this save and drop a read that landed during the write.
            # Named explicitly so the page shows the connection it just wrote
            # rather than whichever card was clicked last - even when the round
            # record below fails and we have to synthesize the verification.
            result['client_id'] = connection['id']
            folders = project_folders()
            try:
                store.mark_config_written(connection['id'], result['target'], result['backup_id'],
                                          baseline_at=result['written_at'])
            except Exception:
                # One retry: a transient SQLite lock should not leave the owner
                # without a backup id or a usable "配置已写入" box after a real
                # write. A second failure still returns success for the write
                # itself - the file and credential are already in place.
                try:
                    store.mark_config_written(connection['id'], result['target'],
                                              result['backup_id'],
                                              baseline_at=result['written_at'])
                except Exception:
                    result['round_record_failed'] = True
                    row = next((c for c in store.clients()
                                if c['id'] == connection['id']), None)
                    last_read = row.get('last_read_at') if row else None
                    result['verification'] = connections.verification(
                        {'name': preview['client'], 'created_at': result['written_at'],
                         'last_read_at': last_read,
                         'verify': {'baseline_at': result['written_at'],
                                    'target': result['target'],
                                    'backup_id': result['backup_id']}},
                        connections.same_name_configs(preview['client'], folders))
                    return result
            row = next((c for c in store.clients() if c['id'] == connection['id']), None)
            if row is not None:
                result['verification'] = verification_for(row, folders)
            return result
        elif action == 'restore-config':
            result = connections.restore(root, data['backup_id'])
            # The config the round was verifying has just been rolled back.
            # Optional client_id covers the case where the write succeeded but
            # the round was never recorded under this backup id: the file can
            # still be restored, and the open connection's round should close.
            closed = store.mark_config_restored(data['backup_id'],
                                                client=data.get('client_id'))
            client_id = closed.get('client')
            result['client_id'] = client_id
            if client_id:
                row = next((c for c in store.clients() if c['id'] == client_id), None)
                if row is not None:
                    result['verification'] = verification_for(row, project_folders())
            return result
        elif action == 'feedback':
            store.feedback(**data)
        else:
            raise HTTPException(404, '未知操作')
        return {'status': 'ok'}

    return app
