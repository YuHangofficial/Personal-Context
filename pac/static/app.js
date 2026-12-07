'use strict';
/* Personal Context — management UI.
   Data lives in the local SQLite store; this file only renders it and calls the
   owner API. Nothing here is persisted in the browser. */

const $ = id => document.getElementById(id);
const el = (tag, text, parent) => {
  const node = document.createElement(tag);
  if (text !== undefined && text !== null) node.textContent = text;
  if (parent) parent.append(node);
  return node;
};
const clear = node => { while (node.firstChild) node.removeChild(node.firstChild); return node; };

/* ── Feedback ───────────────────────────────────────────────────────── */

let noticeTimer = null;
function tell(message, kind = 'info') {
  const box = $('notice');
  box.className = kind;
  box.textContent = message;
  box.hidden = !message;
  clearTimeout(noticeTimer);
  // Errors stay until the next action; confirmations fade.
  if (message && kind !== 'error') noticeTimer = setTimeout(() => { box.hidden = true; }, 5000);
}
function fail(error) {
  const message = (error && error.message) || String(error);
  tell(message, 'error');
}

let busy = false;
async function run(fn) {
  if (busy) return;
  busy = true;
  try { await fn(); }
  catch (error) { fail(error); }
  finally { busy = false; }
}

/* Display-only updates must never be dropped.
   `run` guards actions so they cannot overlap; routing the search through it
   meant that typing while anything else was in flight did nothing at all - the
   list kept showing the previous results and no error appeared. Searching,
   sorting and filtering are independent reads, so they always run. */
async function updateView(fn) {
  try { await fn(); }
  catch (error) { fail(error); }
}

/* ── API ────────────────────────────────────────────────────────────── */

let csrf = '';
let state = {};

async function api(path, body) {
  const options = { method: body === undefined ? 'GET' : 'POST', cache: 'no-store' };
  if (body !== undefined) {
    options.headers = { 'Content-Type': 'application/json', 'X-CSRF-Token': csrf };
    options.body = JSON.stringify(body);
  }
  const response = await fetch('/api/' + path, options);
  let payload;
  try { payload = await response.json(); }
  catch { throw new Error(`服务器返回了无法解析的内容（HTTP ${response.status}）`); }
  if (!response.ok) throw new Error(payload.error || payload.detail || `请求失败（HTTP ${response.status}）`);
  return payload;
}
const act = (name, data) => api('action/' + name, data);

/* ── Formatting ─────────────────────────────────────────────────────── */

function relative(iso) {
  if (!iso) return '还没有';
  const then = new Date(iso);
  if (Number.isNaN(then.getTime())) return iso;
  const seconds = (Date.now() - then.getTime()) / 1000;
  if (seconds < 60) return '刚刚';
  if (seconds < 3600) return `${Math.floor(seconds / 60)} 分钟前`;
  if (seconds < 86400) return `${Math.floor(seconds / 3600)} 小时前`;
  if (seconds < 86400 * 30) return `${Math.floor(seconds / 86400)} 天前`;
  return then.toLocaleDateString('zh-CN');
}
function absolute(iso) {
  if (!iso) return '—';
  const then = new Date(iso);
  if (Number.isNaN(then.getTime())) return iso;
  return then.toLocaleString('zh-CN', { dateStyle: 'medium', timeStyle: 'short' });
}
const bytes = n => n < 1024 ? `${n} B`
  : n < 1024 * 1024 ? `${(n / 1024).toFixed(1)} KB`
  : `${(n / 1048576).toFixed(1)} MB`;

function snippet(text, limit = 160) {
  const flat = (text || '').replace(/\s+/g, ' ').trim();
  return flat.length > limit ? flat.slice(0, limit) + '…' : flat;
}

/* ── Confirm dialog ─────────────────────────────────────────────────── */

function confirmAction({ title, body, confirm = '确定', danger = false }) {
  return new Promise(resolve => {
    const dialog = el('dialog');
    const form = el('form', undefined, dialog);
    form.method = 'dialog';
    el('h2', title, form);
    if (body) el('p', body, form);
    const actions = el('div', 'actions', form);
    const ok = el('button', confirm, actions);
    ok.type = 'button';
    if (danger) ok.className = 'primary danger';
    else ok.className = 'primary';
    const cancel = el('button', '取消', actions);
    cancel.type = 'button';
    let answer = false;
    ok.onclick = () => { answer = true; dialog.close(); };
    cancel.onclick = () => dialog.close();
    dialog.addEventListener('close', () => { dialog.remove(); resolve(answer); });
    document.body.append(dialog);
    dialog.showModal();
    cancel.focus();
  });
}

function promptAction({ title, label, value = '', confirm = '保存' }) {
  return new Promise(resolve => {
    const dialog = el('dialog');
    const form = el('form', undefined, dialog);
    form.method = 'dialog';
    el('h2', title, form);
    const field = el('label', label, form);
    field.className = 'field';
    const input = el('input', undefined, field);
    input.value = value;
    input.maxLength = 24;
    const error = el('p', undefined, form);
    error.className = 'callout danger';
    error.hidden = true;
    const actions = el('div', 'actions', form);
    let answer = null;
    const ok = el('button', confirm, actions);
    ok.type = 'button';
    ok.className = 'primary';
    ok.onclick = () => {
      const text = input.value.trim();
      if (!text) { error.hidden = false; error.textContent = '名称不能为空。'; input.focus(); return; }
      answer = text;
      dialog.close();
    };
    const cancel = el('button', '取消', actions);
    cancel.type = 'button';
    cancel.onclick = () => dialog.close();
    input.addEventListener('keydown', event => {
      if (event.key === 'Enter') { event.preventDefault(); ok.click(); }
    });
    dialog.addEventListener('close', () => { dialog.remove(); resolve(answer); });
    document.body.append(dialog);
    dialog.showModal();
    input.focus();
    input.select();
  });
}

/* ── Navigation ─────────────────────────────────────────────────────── */

const PAGES = {
  overview: ['总览', '你的上下文里有什么，最近发生了什么，需要决定时也在这里。'],
  collect: ['AI 写入', '生成采集提示词、导入 AI 报告、逐条审核。'],
  access: ['AI 读取', '按 AI、按类别、按单条记忆控制读取权限。'],
  library: ['人生档案', '按时间线或分类浏览、搜索、修改你的每一条记录，并写下复盘。'],
  connect: ['连接中心', '决定哪些 AI 和应用可以读到这些内容，并导入外部文件资料。'],
  settings: ['设置', '数据管理、导出、备份、分类和隐私。'],
};
let currentPage = 'overview';

/* PAC-UX-03：做决定 / 导入 / 导出不再是独立导航页。旧页面编号仍然有效，
   安全重定向到新归位：做决定 → 总览内的决策视图；导入 → 连接中心；
   导出 → 设置的数据管理。业务功能、数据和后端接口都不变。 */
let decisionViewOpen = false;

function page(id) {
  let focusId = null;
  if (id === 'decisions') { id = 'overview'; focusId = 'decision-view'; }
  else if (id === 'import') { id = 'connect'; focusId = 'import-block'; }
  else if (id === 'export') { id = 'settings'; focusId = 'set-export'; }
  if (!PAGES[id]) id = 'overview';
  // 决策视图属于总览：切换到其他页面或回到总览本体时都先收起它。
  if (decisionViewOpen && (id !== 'overview' || focusId !== 'decision-view')) closeDecisionView();
  currentPage = id;
  const [title, subtitle] = PAGES[id];
  $('page-title').textContent = title;
  $('page-subtitle').textContent = subtitle;
  for (const button of document.querySelectorAll('#nav [data-page]'))
    button.setAttribute('aria-current', button.dataset.page === id ? 'page' : 'false');
  for (const panel of document.querySelectorAll('[data-panel]')) panel.hidden = panel.id !== id;
  window.scrollTo({ top: 0 });
  if (id === 'overview' && focusId !== 'decision-view') renderOverview();
  if (id === 'collect') renderCollect();
  if (id === 'access') renderAccess();
  if (id === 'library') renderLibrary();
  // 登录只加载了会话数据：连接页的 AI 列表与外部资料状态必须在进入时就按真实
  // 状态渲染，否则被撤销的连接、被暂停的来源在下一次刷新之前根本看不到。
  if (id === 'connect') { renderClients(); renderSources(); renderImportHistory(); }
  if (id === 'settings') renderSettings();
  if (focusId === 'decision-view') openDecisionView();
  else if (focusId) {
    const target = $(focusId);
    if (target) target.scrollIntoView({ block: 'start' });
  }
}

/* ── Session ────────────────────────────────────────────────────────── */

const launchTicket = new URLSearchParams(location.hash.slice(1)).get('launch');
if (location.hash) history.replaceState(null, '', location.pathname);

async function enter() {
  // 先完成会话数据加载，再展示外壳：否则导航立即可点，而登录动作还占用
  // run() 的 busy 锁，紧接着点击任何动作都会被静默丢弃（竞态）。
  state = await api('state');
  await refreshProfile();
  $('login').hidden = true;
  $('shell').hidden = false;
  $('test-banner').hidden = !state.test_mode;
  renderHome();
  page(currentPage);
}

let profile = { items: [] };
async function refreshProfile() {
  profile = await api('profile?history=' + ($('lib-history').checked ? 'true' : 'false'));
}

async function refresh() {
  state = await api('state');
  $('test-banner').hidden = !state.test_mode;
  await refreshProfile();
  renderHome();
  renderPending();
  renderClients();
  renderSources();
  renderRules();
  if (currentPage === 'overview' && !decisionViewOpen) renderOverview();
  if (currentPage === 'library') renderLibrary();
  if (decisionViewOpen) await loadDecisions();
  if (currentPage === 'settings') renderSettings();
  if (currentPage === 'connect') renderImportHistory();
}

function renderHome() {
  const active = (state.clients || []).filter(c => !c.revoked && c.project === null);
  const pending = new Set((state.pending || []).map(p => JSON.stringify(p.entries))).size;
  const total = (profile.items || []).filter(m => m.status === 'active').length;
  const nudge = $('ov-attention');
  if (!nudge) return;
  if (pending) {
    nudge.hidden = false;
    nudge.className = 'callout warn';
    $('ov-attention-title').textContent = `${pending} 件事需要你确认`;
    $('ov-attention-body').textContent = 'AI 想记住这些内容，需要你决定是否同意。';
    $('ov-attention-go').textContent = '去处理';
    $('ov-attention-go').onclick = () => { page('settings'); $('pending-list').scrollIntoView({ block: 'center' }); };
  } else if (!active.length && total > 0) {
    nudge.hidden = false;
    nudge.className = 'callout info';
    $('ov-attention-title').textContent = '还没有 AI 能读到这些内容';
    $('ov-attention-body').textContent = '连接一个 AI，它就能在你允许的范围内了解你；也可以只导出给别的模型用。';
    $('ov-attention-go').textContent = '去连接';
    $('ov-attention-go').onclick = () => page('connect');
  } else {
    nudge.hidden = true;
  }
}

/* ── Overview ───────────────────────────────────────────────────────── */

async function renderOverview() {
  // 决策视图打开时，总览本体必须保持收起，否则两者会在页面里上下堆叠。
  if (decisionViewOpen) return;
  $('ov-loading').hidden = false;
  $('ov-body').hidden = true;
  let data;
  try { data = await api('overview'); }
  catch (error) { fail(error); $('ov-loading').textContent = '读取失败，请点右上角“刷新”重试。'; return; }
  $('ov-loading').hidden = true;
  $('ov-body').hidden = false;

  const stats = clear($('ov-stats'));
  const add = (label, value, note) => {
    const wrap = el('div', undefined, stats);
    el('dt', label, wrap);
    const dd = el('dd', String(value), wrap);
    if (note) el('small', note, dd);
  };
  add('上下文总数', data.total, '条');
  add('AI 会读到', data.facts, '条');
  add('本地笔记', data.notes, '条');
  add('已连接的 AI', data.agents, '个');
  add('待你确认', data.pending_review, '条');

  const used = data.used_categories || [];
  const list = clear($('ov-categories'));
  $('ov-categories-empty').hidden = used.length > 0;
  const max = Math.max(1, ...used.map(c => c.count));
  for (const category of used) {
    const item = el('li', undefined, list);
    const name = el('span', category.name, item); name.className = 'bar-name';
    const count = el('span', `${category.count} 条`, item); count.className = 'bar-count';
    const bar = el('span', undefined, item); bar.className = 'bar';
    el('i', undefined, bar).style.width = `${Math.round(category.count / max * 100)}%`;
  }

  const recent = clear($('ov-recent'));
  $('ov-recent-empty').hidden = data.recent.length > 0;
  const verb = { created: '新增', updated: '修改', deleted: '删除' };
  for (const event of data.recent) {
    const item = el('li', undefined, recent);
    const what = el('span', `${verb[event.kind] || event.kind}：${event.title || '未命名'}`, item);
    what.className = 'what';
    what.title = event.title || '';
    el('span', relative(event.at), item).className = 'when';
  }

  const kv = clear($('ov-storage'));
  const put = (key, value) => { el('dt', key, kv); el('dd', value, kv); };
  put('数据位置', data.storage.path);
  put('占用空间', `${bytes(data.storage.bytes)}（${data.storage.file_count} 个文件）`);
  put('导入次数', data.imports.count
    ? `${data.imports.count} 次，最近一次：${data.imports.last.filename}（${relative(data.imports.last.at)}）`
    : '还没有导入过文件');
  put('带标签的条目', `${data.with_tags} 条`);
  put('自检', data.integrity.orphan_meta === 0 ? '正常' : `发现 ${data.integrity.orphan_meta} 条孤立记录`);
  $('foot-path').textContent = '数据目录：' + data.storage.path;
}

/* ── Library ────────────────────────────────────────────────────────── */

let library = { items: [], total: 0, categories: [] };
let selectedId = null;
let searchTimer = null;
let categoriesInFlight = null;

/* Every category picker in the app reads from here. Loaded on demand rather than
   once at start-up: a single failed load used to leave every dropdown silently
   empty, which looks like a broken control rather than a failed request. */
function forgetCategories() {
  library.categories = [];
  categoriesInFlight = null;
}

async function ensureCategories() {
  if (library.categories && library.categories.length) return library.categories;
  if (!categoriesInFlight) {
    categoriesInFlight = api('context/categories')
      .then(data => { library.categories = data.categories || []; return library.categories; })
      .finally(() => { categoriesInFlight = null; });
  }
  try {
    return await categoriesInFlight;
  } catch (error) {
    tell('读取分类失败：' + error.message + '。请点右边的“刷新”重试。', 'error');
    return library.categories || [];
  }
}

/* The selected category lives here, not in the chip row.
   It used to be read back from `[aria-pressed="true"]`, but renderLibraryFilters
   clears the row before querying it and the click handler never recorded the
   selection - so every click re-read "all" and the category filter did nothing. */
let activeCategory = 'all';

const libQuery = () => ({
  query: $('lib-search').value.trim(),
  category: activeCategory,
  sort: $('lib-sort').value,
  history: $('lib-history').checked,
});

async function loadLibrary() {
  const { query, category, sort, history } = libQuery();
  const params = new URLSearchParams({ query, sort, history: String(history), limit: '500' });
  if (category && category !== 'all') params.set('category', category);
  library = await api('context?' + params);
}

async function renderLibrary() {
  try { await loadLibrary(); }
  catch (error) { fail(error); return; }
  renderLibraryFilters();
  renderLibraryList();
  renderLibraryDetail();
}

function renderLibraryFilters() {
  const box = clear($('lib-categories'));
  const active = activeCategory;
  const used = (library.categories || []).filter(c => c.count > 0);
  const make = (id, label, count) => {
    const button = el('button', label, box);
    button.type = 'button';
    button.dataset.category = id;
    button.setAttribute('aria-pressed', String(id === active));
    if (count) el('span', String(count), button).className = 'chip-count';
    button.onclick = () => {
      activeCategory = id;
      selectedId = null;
      renderLibrary();
    };
  };
  make('all', '全部', library.total);
  for (const category of used) make(category.id, category.name, category.count);
}

function renderLibraryList() {
  const list = clear($('lib-list'));
  const items = library.items || [];
  const timeline = $('lib-view').value === 'timeline';
  if (timeline) return renderLibraryTimeline(list, items);
  const empty = $('lib-empty');
  empty.hidden = items.length > 0;
  if (!items.length) {
    const { query, category } = libQuery();
    const filtering = Boolean(query) || (category && category !== 'all');
    clear($('lib-empty-title'));
    el('strong', filtering ? '没有找到匹配的内容' : '还没有任何上下文', $('lib-empty-title'));
    $('lib-empty-body').textContent = filtering
      ? '试试换个关键词，或者点上面的“全部”看所有内容。'
      : '上下文就是你希望 AI 长期记住的关于你的事情。先加一条试试。';
    $('lib-empty-action').hidden = filtering;
    $('lib-count').textContent = '';
    return;
  }
  $('lib-count').textContent = `共 ${library.total} 条${library.total > items.length ? `，显示前 ${items.length} 条` : ''}`;
  for (const entry of items) {
    const li = el('li', undefined, list);
    const button = el('button', undefined, li);
    button.type = 'button';
    button.className = 'lib-item';
    button.setAttribute('aria-current', String(entry.id === selectedId));
    const row1 = el('div', undefined, button); row1.className = 'row1';
    el('span', entry.title, row1).className = 'title';
    el('span', relative(entry.updated_at), row1).className = 'when';
    el('p', snippet(entry.content) || '（没有正文）', button).className = 'snippet';
    const row2 = el('div', undefined, button); row2.className = 'row2';
    addKindBadges(row2, entry);
    button.onclick = () => { selectedId = entry.id; renderLibrary(); };
  }
}

/* 时间线视图：按月份分组展示条目变化，只换视图不换数据源。 */
function renderLibraryTimeline(list, items) {
  const empty = $('lib-empty');
  empty.hidden = items.length > 0;
  const groups = new Map();
  for (const entry of items) {
    const month = (entry.updated_at || entry.created_at || '').slice(0, 7);
    const key = month || '未知时间';
    if (!groups.has(key)) groups.set(key, []);
    groups.get(key).push(entry);
  }
  $('lib-count').textContent = `时间线 · 共 ${library.total} 条`;
  for (const [month, entries] of groups) {
    const li = el('li', undefined, list); li.className = 'timeline-group';
    el('h3', month, li).className = 'timeline-month';
    const inner = el('ol', undefined, li); inner.className = 'lib-list nested';
    for (const entry of entries) {
      const row = el('li', undefined, inner);
      const button = el('button', undefined, row);
      button.type = 'button';
      button.className = 'lib-item';
      button.setAttribute('aria-current', String(entry.id === selectedId));
      const row1 = el('div', undefined, button); row1.className = 'row1';
      el('span', entry.title, row1).className = 'title';
      el('span', relative(entry.updated_at), row1).className = 'when';
      el('p', snippet(entry.content) || '（没有正文）', button).className = 'snippet';
      const row2 = el('div', undefined, button); row2.className = 'row2';
      addKindBadges(row2, entry);
      button.onclick = () => { selectedId = entry.id; renderLibrary(); };
    }
  }
}

/* The kind badge and the category chip would otherwise say the same thing twice
   for an entry filed under the default "本地笔记" category. */
function addKindBadges(parent, entry) {
  const kind = entry.is_fact ? 'AI 会读到' : '本地笔记';
  const badge = el('span', kind, parent);
  badge.className = 'badge ' + (entry.is_fact ? 'fact' : 'note');
  if (entry.category_name && entry.category_name !== kind)
    el('span', entry.category_name, parent).className = 'tag';
  if (entry.status !== 'active') el('span', '历史版本', parent).className = 'badge state';
  for (const tag of entry.tags) el('span', '#' + tag, parent).className = 'tag';
}

function renderLibraryDetail() {
  const box = $('lib-detail');
  const body = $('lib-body');
  clear(box);
  const entry = (library.items || []).find(e => e.id === selectedId);
  if (!entry) {
    box.className = 'lib-detail empty-detail';
    box.textContent = '从左边选一条看看，或者点“＋ 添加”新建一条。';
    body.classList.remove('detail-only');
    return;
  }
  box.className = 'lib-detail';
  body.classList.add('detail-only');
  if (window.matchMedia('(max-width: 1000px)').matches)
    $('library').scrollIntoView({ block: 'start' });

  const back = el('button', '← 返回列表', box);
  back.className = 'quiet back';
  back.onclick = () => { selectedId = null; renderLibrary(); };

  el('h2', entry.title, box);
  const badges = el('div', undefined, box); badges.className = 'row2';
  addKindBadges(badges, entry);
  el('div', entry.content, box).className = 'detail-body';

  const meta = el('div', undefined, box); meta.className = 'detail-meta';
  const dl = el('dl', undefined, meta);
  const put = (key, value) => { el('dt', key, dl); el('dd', value || '—', dl); };
  put('来源', entry.origin_label);
  put('记录者', entry.author);
  put('创建时间', absolute(entry.created_at));
  put('最后修改', absolute(entry.updated_at));
  put('版本', `第 ${entry.version} 版`);
  if (entry.evidence) put('依据', entry.evidence);

  // 历史版本：勾选“含历史版本”后，同一 id 的所有版本都会出现在列表数据里。
  const versions = (library.items || []).filter(e => e.id === entry.id)
    .sort((a, b) => b.version - a.version);
  if (versions.length > 1) {
    const hist = el('details', undefined, box); hist.className = 'detail-history';
    el('summary', `历史版本（${versions.length - 1} 个旧版本）`, hist);
    for (const old of versions.slice(1)) {
      const div = el('div', undefined, hist); div.className = 'history-version';
      el('strong', `第 ${old.version} 版 · ${absolute(old.updated_at)}`, div);
      el('p', snippet(old.content) || '（正文已随删除清空）', div).className = 'hint';
    }
  } else if (!libQuery().history) {
    el('p', '勾选上方的“含历史版本”可以看到这条记录的旧版本。', box).className = 'hint';
  }

  const actions = el('div', undefined, box); actions.className = 'detail-actions';
  const edit = el('button', '修改', actions); edit.className = 'primary';
  edit.onclick = () => openEditor(entry);
  const copy = el('button', '复制正文', actions);
  copy.onclick = () => run(async () => {
    await copyText(entry.content);
    tell('正文已复制到剪贴板。', 'ok');
  });
  const remove = el('button', '删除', actions); remove.className = 'danger';
  remove.onclick = () => run(async () => {
    const yes = await confirmAction({
      title: '删除这条上下文？',
      body: `「${entry.title}」会被删除，包括它的历史版本。已经导出给 AI 的副本不会一起删除。`,
      confirm: '删除', danger: true,
    });
    if (!yes) return;
    await act('context-delete', { id: entry.id });
    selectedId = null;
    await refresh();
    tell('已删除。', 'ok');
  });
}

/* ── Editor dialog ──────────────────────────────────────────────────── */

let editing = null;

function fillCategorySelect(select, selected) {
  clear(select);
  const builtin = el('optgroup', undefined, select);
  builtin.label = 'AI 会读到的事实';
  const custom = el('optgroup', undefined, select);
  custom.label = '只保存在本地的笔记';
  for (const category of library.categories || []) {
    const option = el('option', category.name, category.builtin ? builtin : custom);
    option.value = category.id;
    if (category.id === selected) option.selected = true;
  }
}

async function openEditor(entry = null) {
  editing = entry;
  await ensureCategories();
  if (!library.categories.length) return;   // ensureCategories already explained why
  $('editor-title').textContent = entry ? '修改这条上下文' : '添加一条上下文';
  $('ed-title').value = entry ? (entry.has_custom_title ? entry.title : '') : '';
  $('ed-content').value = entry ? entry.content : '';
  $('ed-tags').value = entry ? entry.tags.join(', ') : '';
  fillCategorySelect($('ed-category'), entry ? entry.category : 'notes');
  $('ed-delete').hidden = !entry;
  $('ed-error').hidden = true;
  updateCount();
  await checkConflict();
  $('editor').showModal();
  ($('ed-content').value ? $('ed-content') : $('ed-title')).focus();
}

function updateCount() {
  const length = $('ed-content').value.length;
  $('ed-count').textContent = length.toLocaleString('zh-CN');
  $('ed-count').parentElement.classList.toggle('hint', length <= 8000);
  $('ed-count').style.color = length > 8000 ? 'var(--danger)' : '';
}

async function checkConflict() {
  const category = $('ed-category').value;
  const note = $('ed-fact-note');
  try {
    const info = await act('context-conflict', { category });
    if (!info.is_fact) {
      note.hidden = false;
      note.className = 'callout info';
      note.textContent = '这条会作为「本地笔记」保存，只有你自己看得到，不会被任何 AI 读到。';
      return;
    }
    if (info.replaces && (!editing || info.replaces.id !== editing.id)) {
      note.hidden = false;
      note.className = 'callout warn';
      note.textContent = `「${info.category_name}」现在已经有内容了：「${snippet(info.replaces.content, 60)}」。`
        + '保存会替换掉原来那条，旧版本会保留在历史里。';
    } else {
      note.hidden = false;
      note.className = 'callout info';
      note.textContent = `这条会作为「${info.category_name}」保存，已连接的 AI 在你允许的范围内能读到它。`;
    }
  } catch { note.hidden = true; }
}

async function saveEditor() {
  const content = $('ed-content').value.trim();
  const error = $('ed-error');
  error.hidden = true;
  if (!content) {
    error.hidden = false;
    error.textContent = '请先写一点内容。';
    $('ed-content').focus();
    return;
  }
  if (content.length > 8000) {
    error.hidden = false;
    error.textContent = `内容有 ${content.length.toLocaleString('zh-CN')} 字，超过 8000 字上限，请拆成两条。`;
    return;
  }
  const payload = {
    content,
    title: $('ed-title').value.trim(),
    category: $('ed-category').value,
    tags: $('ed-tags').value,
  };
  try {
    let result;
    if (editing) {
      result = await act('context-update', { ...payload, id: editing.id, expected_version: editing.version });
    } else {
      result = await act('context-create', payload);
    }
    if (result.status !== 'saved' || !result.entry) {
      // The server refused the write and said why; never pretend it saved.
      error.hidden = false;
      error.textContent = result.reason
        ? `${result.reason}。请关掉这个窗口，刷新后再试。`
        : '这次没有保存成功。请刷新后重试。';
      await refresh();
      return;
    }
    selectedId = result.entry.id;
    // 先完成刷新再关对话框：对话框关闭是「保存动作已结束」的可见信号。
    // 若先关闭，紧接着的点击会撞上 run() 的 busy 锁被静默丢弃（竞态）。
    await refresh();
    $('editor').close();
    tell(result.replaced ? '已保存，并替换了原来的内容。旧版本仍保留在历史里。' : '已保存。', 'ok');
  } catch (err) {
    error.hidden = false;
    error.textContent = err.message;
  }
}

$('ed-save').onclick = () => run(saveEditor);
$('ed-cancel').onclick = () => $('editor').close();
$('ed-category').onchange = () => run(checkConflict);
$('ed-content').oninput = updateCount;
$('ed-delete').onclick = () => run(async () => {
  if (!editing) return;
  const yes = await confirmAction({
    title: '删除这条上下文？',
    body: `「${editing.title}」会被删除，包括它的历史版本。`,
    confirm: '删除', danger: true,
  });
  if (!yes) return;
  await act('context-delete', { id: editing.id });
  $('editor').close();
  selectedId = null;
  await refresh();
  tell('已删除。', 'ok');
});

$('lib-new').onclick = () => run(() => openEditor(null));
$('lib-empty-action').onclick = () => run(() => openEditor(null));
$('lib-search').oninput = () => {
  clearTimeout(searchTimer);
  searchTimer = setTimeout(() => updateView(renderLibrary), 220);
};
$('lib-sort').onchange = () => updateView(renderLibrary);
$('lib-history').onchange = () => updateView(renderLibrary);

/* ── Decisions ──────────────────────────────────────────────────────── */

// Drafts and packet bodies live only in memory/DOM. After a reload, an available
// agent invitation can be reconstructed from the share ID; its packet cannot.
let decisions = { items: [] };
const deletedDecisionIds = new Set();
let decisionsLoaded = false;
let selectedDecisionId = null;
let decisionQueryOwner = null;
let decisionCandidates = [];
let decisionCandidatesQuery = null;
let decisionPreview = null;
let decisionPreviewEpoch = 0;
let decisionListRead = 0;
let decisionCandidateRead = 0;
let decisionDeletingId = null;

/* PAC-UX-03：决策视图并入总览。打开时收起总览本体，关闭时恢复并把焦点
   还给入口按钮。以前的问题、分享记录与分析回顾仍在同一个列表里。 */
function openDecisionView() {
  decisionViewOpen = true;
  $('ov-body').hidden = true;
  $('ov-loading').hidden = true;
  $('decisions').hidden = false;
  if (!decisionsLoaded) updateView(loadDecisions);
  else renderDecisionClients();
  $('decision-question').focus();
}

function closeDecisionView() {
  decisionViewOpen = false;
  $('decisions').hidden = true;
  $('ov-body').hidden = false;
  if (!$('overview').hidden) $('ov-decision-open').focus();
}

$('ov-decision-open').onclick = () => page('decisions');
$('decision-close').onclick = () => closeDecisionView();

const decisionCurrent = () => decisionDeletingId === null && !deletedDecisionIds.has(selectedDecisionId)
  ? (decisions.items || []).find(item => item.id === selectedDecisionId) : undefined;
const decisionValue = value => value === null || value === undefined || value === ''
  ? '未提供' : typeof value === 'object' ? JSON.stringify(value, null, 2) : String(value);

function clearDecisionResult() {
  $('decision-share-result').hidden = true;
  $('decision-result-text').value = '';
  $('decision-result-meta').textContent = '';
  $('decision-copy').disabled = true;
}

function clearDecisionDrafts() {
  for (const form of document.querySelectorAll('.decision-record-form')) form.reset();
}

function invalidateDecisionPreview() {
  decisionPreviewEpoch++;
  decisionPreview = null;
  $('decision-preview-screen').hidden = true;
  $('decision-preview-packet').textContent = '';
  $('decision-preview-items').textContent = '';
  $('decision-preview-hash').textContent = '';
  updateDecisionPreviewButton();
}

function decisionSelectedItems() {
  return [...$('decision-candidates').querySelectorAll('input[type="checkbox"]:checked')]
    .map(input => input.decisionItem);
}

function decisionMode() {
  return document.querySelector('input[name="decision-mode"]:checked').value;
}

function updateDecisionPreviewButton() {
  const count = decisionSelectedItems().length;
  $('decision-selection-count').textContent = `已选择 ${count} / 16 条。`
    + (count > 16 ? '一次最多分享 16 条，请取消几项。' : '');
  $('decision-preview').disabled = !decisionCurrent() || !count || count > 16
    || decisionCandidatesQuery === null || decisionCandidatesQuery !== $('decision-query').value.trim()
    || (decisionMode() === 'agent' && !decisionClients().some(c => c.id === $('decision-client').value));
}

function decisionClients() {
  return (state.clients || []).filter(client =>
    (client.revoked === 0 || client.revoked === false) && Boolean(client.profile));
}

function renderDecisionClients() {
  const select = $('decision-client');
  const previous = select.value;
  clear(select);
  const available = decisionClients();
  for (const client of available) {
    const option = el('option', clientName[client.name] || client.name, select);
    option.value = client.id;
  }
  if (available.some(client => client.id === previous)) select.value = previous;
  if (previous && select.value !== previous) {
    clearDecisionResult();
    invalidateDecisionPreview();
  }
  $('decision-agent-option').disabled = !available.length;
  if (!available.length && decisionMode() === 'agent') {
    document.querySelector('input[name="decision-mode"][value="manual"]').checked = true;
    clearDecisionResult();
    invalidateDecisionPreview();
  }
  syncDecisionMode();
}

function syncDecisionMode() {
  const agent = decisionMode() === 'agent';
  $('decision-client-field').hidden = !agent;
  $('decision-client-note').hidden = Boolean($('decision-client').value);
  updateDecisionPreviewButton();
}

async function loadDecisions({ preserveResult = false } = {}) {
  if (decisionDeletingId !== null) return;
  const read = ++decisionListRead;
  ++decisionCandidateRead; // An older question's candidate response must not paint this one.
  invalidateDecisionPreview();
  if (!preserveResult) clearDecisionResult();
  decisionCandidates = [];
  decisionCandidatesQuery = null;
  clear($('decision-candidates'));
  updateDecisionPreviewButton();
  $('decision-candidates-empty').hidden = true;
  $('decision-candidates-loading').hidden = true;
  $('decision-candidates-error').hidden = true;
  $('decision-candidates-query').hidden = true;
  $('decision-candidates-truncated').hidden = true;
  $('decision-loading').hidden = false;
  $('decision-error').hidden = true;
  try {
    const data = await api('decisions');
    if (read !== decisionListRead || decisionDeletingId !== null) return;
    if (!Array.isArray(data.items)) throw new Error('问题列表格式不正确，请刷新重试。');
    decisions = { ...data, items: data.items.filter(item => !deletedDecisionIds.has(item.id)) };
    decisionsLoaded = true;
    if (!decisionCurrent()) {
      selectedDecisionId = null;
      decisionQueryOwner = null;
      clearDecisionDrafts();
    }
    renderDecisionList();
    renderDecisionDetail();
  } catch (error) {
    if (read === decisionListRead && decisionDeletingId === null) {
      $('decision-error').textContent = '读取问题失败：' + error.message + '。请点“刷新”重试。';
      $('decision-error').hidden = false;
      throw error;
    }
  } finally {
    if (read === decisionListRead) $('decision-loading').hidden = true;
  }
  if (read === decisionListRead && decisionDeletingId === null && selectedDecisionId)
    await loadDecisionCandidates();
}

function renderDecisionList() {
  const list = clear($('decision-list'));
  const visible = decisions.items.filter(item => item.id !== decisionDeletingId && !deletedDecisionIds.has(item.id));
  $('decision-list-empty').hidden = visible.length > 0 || decisionDeletingId !== null;
  for (const item of visible) {
    const li = el('li', undefined, list);
    const button = el('button', undefined, li);
    button.type = 'button';
    button.className = 'decision-list-item';
    button.setAttribute('aria-current', String(item.id === selectedDecisionId));
    el('strong', item.question, button);
    el('small', `更新于 ${absolute(item.updated_at || item.created_at)} · ${(item.shares || []).length} 条分享记录`, button);
    button.onclick = () => {
      if (decisionDeletingId !== null || deletedDecisionIds.has(item.id) || selectedDecisionId === item.id) return;
      ++decisionListRead;
      ++decisionCandidateRead;
      $('decision-loading').hidden = true;
      selectedDecisionId = item.id;
      decisionCandidates = [];
      decisionCandidatesQuery = null;
      clear($('decision-candidates'));
      $('decision-candidates-query').hidden = true;
      $('decision-candidates-empty').hidden = true;
      $('decision-candidates-error').hidden = true;
      $('decision-candidates-truncated').hidden = true;
      clearDecisionDrafts();
      clearDecisionResult();
      invalidateDecisionPreview();
      updateDecisionPreviewButton();
      renderDecisionList();
      renderDecisionDetail();
      $('decision-title').focus();
      updateView(loadDecisionCandidates);
    };
  }
}

function renderDecisionDetail() {
  const item = decisionCurrent();
  $('decision-detail-empty').hidden = Boolean(item);
  $('decision-detail-body').hidden = !item;
  $('decision-layout').classList.toggle('detail-only', Boolean(item));
  if (!item) {
    $('decision-title').textContent = '';
    $('decision-meta').textContent = '';
    $('decision-query').value = '';
    decisionQueryOwner = null;
    clear($('decision-shares'));
    clear($('decision-records'));
    return;
  }
  if (decisionQueryOwner !== item.id) {
    // Empty means the server uses the stored question, including 201–1000-character questions.
    $('decision-query').value = '';
    decisionQueryOwner = item.id;
  }
  $('decision-title').textContent = item.question;
  $('decision-meta').textContent = `创建于 ${absolute(item.created_at)} · 更新于 ${absolute(item.updated_at)}`;
  renderDecisionClients();
  renderDecisionShares(item);
  renderDecisionRecords(item);
}

function decisionAgentInvitation(shareId) {
  // The list API retains only the available share ID, never its packet. A share
  // ID tells the designated client what to claim; it is not an authorization.
  return '请通过已连接的 personal-context 工具调用 decision_claim_packet，参数 share_id='
    + shareId + '。这次授权只可领取一次；领取后请单独呈现分析，勿自动保存为画像。';
}

function renderDecisionShares(item) {
  const out = clear($('decision-shares'));
  if (!(item.shares || []).length) {
    el('p', '尚未生成分享。只有确认后才会在这里留下记录。', out).className = 'hint';
    return;
  }
  const status = { available: '待领取', revoked: '已撤销',
    expired: '已过期', invalidated: '已失效' };
  for (const share of item.shares) {
    const card = el('article', undefined, out); card.className = 'decision-history-item';
    const manual = share.mode === 'manual';
    el('strong', manual ? '手动包（由你决定是否发送）'
      : `一次性 AI 领取 · ${share.client_name || '指定 AI'}`, card);
    const stateLabel = manual && share.status === 'delivered' ? '服务端已生成手动包；是否取得或对外发送均未验证'
      : !manual && share.status === 'delivered' ? '指定 AI 已领取'
        : status[share.status] || decisionValue(share.status);
    el('p', `状态：${stateLabel} · 创建于 ${absolute(share.created_at)}`
      + (manual ? '' : ` · 到期：${absolute(share.expires_at)}`), card).className = 'hint';
    if (!manual && share.delivered_at)
      el('p', `领取于 ${absolute(share.delivered_at)}`, card).className = 'hint';
    if (!manual && share.status === 'available' && typeof share.id === 'string') {
      el('p', `分享编号：${share.id}`, card).className = 'decision-identity';
      const label = el('label', '给指定 AI 的邀请（可在刷新后复制）', card);
      label.className = 'field';
      const invitation = el('textarea', undefined, label);
      invitation.className = 'decision-invitation';
      invitation.rows = 3;
      invitation.readOnly = true;
      invitation.value = decisionAgentInvitation(share.id);
      el('p', '只在授权仍有效时可领取一次；分享编号本身没有读取权限，必须由指定 AI 使用自己的有效凭据和已有类别、来源权限。此处不会重新显示包正文。', card).className = 'hint';
      const actions = el('div', undefined, card); actions.className = 'actions';
      const copy = el('button', '复制此邀请', actions); copy.type = 'button'; copy.className = 'small';
      copy.onclick = () => run(async () => {
        await copyText(invitation.value);
        tell('已复制邀请。请只交给指定 AI；分享编号本身不具备领取权限。', 'ok');
      });
      const revoke = el('button', '撤销待领取授权', actions);
      revoke.type = 'button'; revoke.className = 'small danger';
      revoke.setAttribute('aria-label', `撤销问题「${item.question}」的待领取授权 ${share.id}`);
      revoke.onclick = () => run(async () => {
        if (!decisionCurrent()?.shares?.some(entry => entry.id === share.id && entry.status === 'available'))
          throw new Error('这次授权不再显示为待领取，请刷新核对状态。');
        const yes = await confirmAction({
          title: '撤销这次待领取授权？',
          body: '撤销只能阻止尚未发生的领取；如果指定 AI 已领取，或有人已复制并粘贴资料，不能收回对方看到的副本。',
          confirm: '撤销待领取授权', danger: true,
        });
        if (!yes) return;
        if (selectedDecisionId !== item.id) return;
        const result = await act('decision-revoke', { id: item.id, share_id: share.id });
        if (result.status !== 'revoked') throw new Error('服务器未确认撤销，请刷新查看状态。');
        await loadDecisions();
        tell('已撤销后续领取；已被看到的副本无法收回。', 'ok');
      });
    }
  }
}

function renderDecisionRecords(item) {
  const out = clear($('decision-records'));
  const kinds = { analysis: 'AI 分析', choice: '我的选择', review: '事后回顾' };
  if (!(item.records || []).length)
    el('p', '还没有分析、选择或回顾记录。三种记录会分别保存。', out).className = 'hint';
  for (const record of item.records || []) {
    const card = el('article', undefined, out); card.className = 'decision-history-item';
    el('strong', kinds[record.kind] || decisionValue(record.kind), card);
    el('small', `${absolute(record.created_at)}${record.source_label ? ` · 来源：${record.source_label}` : ''}`,
      card).className = 'hint';
    el('div', record.content, card).className = 'decision-text';
  }
}

async function loadDecisionCandidates() {
  const item = decisionCurrent();
  if (!item) return;
  const read = ++decisionCandidateRead;
  const query = $('decision-query').value.trim();
  invalidateDecisionPreview();
  decisionCandidates = [];
  decisionCandidatesQuery = null;
  clear($('decision-candidates'));
  updateDecisionPreviewButton();
  $('decision-candidates-empty').hidden = true;
  $('decision-candidates-error').hidden = true;
  $('decision-candidates-query').hidden = true;
  $('decision-candidates-truncated').hidden = true;
  $('decision-candidates-loading').hidden = false;
  try {
    if (query.length > 200) throw new Error('自填检索词最多 200 字，请缩短或留空按问题全文查找');
    // Omit the parameter entirely for the stored question: it may be 1000 chars
    // and should not be copied into a browser request URL.
    const suffix = query ? `?${new URLSearchParams({ query })}` : '';
    const data = await api(`decisions/${encodeURIComponent(item.id)}/candidates${suffix}`);
    if (read !== decisionCandidateRead || decisionDeletingId !== null
      || deletedDecisionIds.has(item.id) || selectedDecisionId !== item.id
      || query !== $('decision-query').value.trim()) return;
    if (!Array.isArray(data.items) || typeof data.query !== 'string')
      throw new Error('候选资料格式不正确，请重新查找。');
    decisionCandidates = data.items;
    decisionCandidatesQuery = query;
    $('decision-candidates-truncated').hidden = !data.truncated;
    renderDecisionCandidates(data.query, data.total);
  } catch (error) {
    if (read === decisionCandidateRead && decisionDeletingId === null
      && !deletedDecisionIds.has(item.id) && selectedDecisionId === item.id
      && query === $('decision-query').value.trim()) {
      $('decision-candidates-error').textContent = '查找候选资料失败：' + error.message + '。请重新查找。';
      $('decision-candidates-error').hidden = false;
      throw error;
    }
  } finally {
    if (read === decisionCandidateRead) $('decision-candidates-loading').hidden = true;
  }
}

function renderDecisionCandidates(serverQuery, total) {
  const list = clear($('decision-candidates'));
  $('decision-candidates-empty').hidden = decisionCandidates.length > 0;
  $('decision-candidates-query').hidden = false;
  $('decision-candidates-query').textContent = `本次用于排序的${$('decision-query').value.trim() ? '自填检索词' : '保存的问题全文'}：${decisionValue(serverQuery)} · 共 ${decisionValue(total)} 条，显示 ${decisionCandidates.length} 条；`
    + `其中 ${decisionCandidates.filter(candidate => candidate.eligible && candidate.id !== undefined && candidate.version !== undefined).length} 条可选择。`;
  const states = { current: '当前事实', historical: '历史版本', disputed: '待确认的修改',
    needs_reconfirmation: '需要重新确认', observation: '观察或笔记' };
  const trust = { user_confirmed: '你已确认', agent_recorded_data: 'AI 记录，未经你确认' };
  decisionCandidates.forEach((candidate, index) => {
    const li = el('li', undefined, list);
    const selectable = candidate.eligible && candidate.id !== undefined && candidate.version !== undefined;
    li.className = 'decision-candidate' + (selectable ? '' : ' blocked');
    const label = el('label', undefined, li); label.className = 'decision-candidate-head';
    const input = el('input', undefined, label); input.type = 'checkbox';
    input.disabled = !selectable;
    input.decisionItem = { id: candidate.id, version: candidate.version };
    if (!selectable) input.setAttribute('aria-describedby', `decision-reason-${index}`);
    el('strong', `第 ${index + 1} 位 · ${decisionValue(candidate.category_name || candidate.category)}`, label);
    input.setAttribute('aria-label', `选择第 ${index + 1} 位 · ${decisionValue(candidate.category_name || candidate.category)}：${snippet(candidate.content, 160)}`);
    el('span', selectable ? '可选择' : '不可分享', label).className =
      'badge ' + (selectable ? 'fact' : 'state');
    el('p', `编号：${decisionValue(candidate.id)} · 第 ${decisionValue(candidate.version)} 版 · 评分：${decisionValue(candidate.score)}`,
      li).className = 'hint';
    el('p', decisionValue(candidate.match_reason), li).className = 'hint';
    el('div', decisionValue(candidate.content), li).className = 'decision-text';
    const meta = el('dl', undefined, li); meta.className = 'decision-candidate-meta';
    for (const [key, value] of [['依据', candidate.evidence], ['当前状态', states[candidate.current_state] || candidate.current_state],
      ['可信度', trust[candidate.trust] || candidate.trust]]) {
      el('dt', key, meta);
      el('dd', decisionValue(value), meta);
    }
    if (!selectable || candidate.reason) {
      const reason = el('p', candidate.reason || '服务端没有说明不可分享的原因，请刷新后再试。', li);
      reason.className = selectable ? 'hint' : 'decision-reason';
      reason.id = `decision-reason-${index}`;
    }
    input.onchange = () => { clearDecisionResult(); invalidateDecisionPreview(); };
  });
  updateDecisionPreviewButton();
}

function decisionDisclosureRequest() {
  const id = selectedDecisionId;
  const items = decisionSelectedItems();
  if (!decisionCurrent() || !items.length) throw new Error('请先选一个问题，并勾选至少一条可分享的资料。');
  if (items.length > 16) throw new Error('一次最多选择 16 条资料，请减少勾选。');
  if (decisionCandidatesQuery === null || decisionCandidatesQuery !== $('decision-query').value.trim())
    throw new Error('检索文字已改变，请先重新查找候选资料。');
  const mode = decisionMode();
  const body = { id, items, mode };
  if (mode === 'agent') {
    const client = decisionClients().find(c => c.id === $('decision-client').value);
    if (!client) throw new Error('请先选择启用个人资料读取的 AI，或改用手动复制。');
    body.client_id = client.id;
  }
  return body;
}

function previewIdentity(items) {
  return items.map(item => `${decisionValue(item.id)}（第 ${decisionValue(item.version)} 版）`).join('、');
}

$('decision-create-form').onsubmit = event => {
  event.preventDefault();
  run(async () => {
    const question = $('decision-question').value.trim();
    if (!question) throw new Error('请先写下要解决的问题。');
    const created = await act('decision-create', { question });
    if (!created.id) throw new Error('服务器没有返回问题编号，请刷新检查是否已创建。');
    $('decision-question').value = '';
    selectedDecisionId = created.id;
    decisionQueryOwner = null;
    clearDecisionDrafts();
    await loadDecisions();
    if (decisionCurrent()) $('decision-title').focus();
    tell('问题已创建。逐条核对候选资料，再决定是否分享。', 'ok');
  });
};

$('decision-delete').onclick = () => run(async () => {
  const item = decisionCurrent();
  if (!item) throw new Error('请先选择要删除的问题。');
  const yes = await confirmAction({
    title: '永久删除这个问题及其记录？',
    body: `「${item.question}」及其预览、分享授权和分析、选择、回顾记录都将从当前数据中永久删除，不能在此页面撤销。待领取授权会失效；以前的备份以及已复制、已粘贴或已领取的副本不会因此被删除。`,
    confirm: '永久删除问题及记录', danger: true,
  });
  if (!yes || selectedDecisionId !== item.id) return;
  decisionDeletingId = item.id;
  $('decision-error').hidden = true;
  ++decisionListRead;
  ++decisionCandidateRead;
  selectedDecisionId = null;
  decisionQueryOwner = null;
  decisionCandidates = [];
  decisionCandidatesQuery = null;
  clear($('decision-candidates'));
  $('decision-candidates-loading').hidden = true;
  $('decision-candidates-query').hidden = true;
  $('decision-candidates-error').hidden = true;
  $('decision-candidates-truncated').hidden = true;
  $('decision-loading').textContent = '正在永久删除问题';
  $('decision-loading').hidden = false;
  clearDecisionDrafts();
  clearDecisionResult();
  invalidateDecisionPreview();
  renderDecisionList();
  renderDecisionDetail();
  try {
    const result = await act('decision-delete', { id: item.id });
    if (result.status !== 'deleted') throw new Error('服务器未确认删除，请刷新问题列表核对状态。');
    // Even a GET started before the delete can complete after this point. Never
    // let its stale copy (or a later cached list response) resurrect the item.
    deletedDecisionIds.add(item.id);
    decisions.items = decisions.items.filter(entry => entry.id !== item.id);
    tell('当前数据中的问题及记录已删除；旧备份和已发出的副本不受影响。', 'ok');
  } catch (error) {
    $('decision-error').textContent = '删除结果尚未确认。请刷新问题列表核对，不要重复提交。';
    $('decision-error').hidden = false;
    throw new Error('删除是否生效尚未确认，请刷新问题列表核对，不要重复提交。' + error.message);
  } finally {
    decisionDeletingId = null;
    $('decision-loading').hidden = true;
    $('decision-loading').textContent = '正在读取问题';
    renderDecisionList();
    renderDecisionDetail();
  }
  try { await loadDecisions(); }
  catch (error) { tell('已删除，但重新读取问题列表失败：' + error.message + '。请稍后刷新。', 'error'); }
  $('decision-list-title').focus();
});

$('decision-back').onclick = () => {
  ++decisionListRead;
  ++decisionCandidateRead;
  $('decision-loading').hidden = true;
  selectedDecisionId = null;
  decisionQueryOwner = null;
  decisionCandidates = [];
  decisionCandidatesQuery = null;
  clear($('decision-candidates'));
  $('decision-candidates-query').hidden = true;
  $('decision-candidates-empty').hidden = true;
  $('decision-candidates-loading').hidden = true;
  $('decision-candidates-error').hidden = true;
  $('decision-candidates-truncated').hidden = true;
  clearDecisionDrafts();
  clearDecisionResult();
  invalidateDecisionPreview();
  updateDecisionPreviewButton();
  renderDecisionList();
  renderDecisionDetail();
  $('decision-list-title').focus();
};

$('decision-search-form').onsubmit = event => {
  event.preventDefault();
  clearDecisionResult();
  updateView(loadDecisionCandidates);
};
$('decision-query').oninput = () => {
  ++decisionCandidateRead;
  $('decision-candidates-loading').hidden = true;
  decisionCandidates = [];
  decisionCandidatesQuery = null;
  clear($('decision-candidates'));
  updateDecisionPreviewButton();
  $('decision-candidates-empty').hidden = true;
  $('decision-candidates-error').hidden = true;
  $('decision-candidates-truncated').hidden = true;
  $('decision-candidates-query').hidden = false;
  $('decision-candidates-query').textContent = '检索文字已改变，点“重新查找”获取候选资料。';
  clearDecisionResult();
  invalidateDecisionPreview();
};
for (const input of document.querySelectorAll('input[name="decision-mode"]'))
  input.onchange = () => { clearDecisionResult(); invalidateDecisionPreview(); syncDecisionMode(); };
$('decision-client').onchange = () => { clearDecisionResult(); invalidateDecisionPreview(); };

$('decision-preview').onclick = () => run(async () => {
  const request = decisionDisclosureRequest();
  const epoch = decisionPreviewEpoch;
  const result = await act('decision-preview', request);
  if (epoch !== decisionPreviewEpoch || selectedDecisionId !== request.id) return;
  if (JSON.stringify(decisionDisclosureRequest()) !== JSON.stringify(request)) return;
  if (typeof result.packet !== 'string' || !/^[a-f0-9]{64}$/.test(result.sha256)
      || !Array.isArray(result.items)) throw new Error('预览内容不完整，不能确认分享。');
  // The preview must identify the same versions that the user checked. Never
  // confirm a packet whose server-side selection differs from the UI selection.
  const identity = entry => JSON.stringify([entry.id, entry.version]);
  const expected = request.items.map(identity).sort();
  const actual = result.items.map(identity).sort();
  if (expected.length !== actual.length || expected.some((key, i) => key !== actual[i]))
    throw new Error('预览与勾选的资料或版本不一致，请刷新后重试。');
  decisionPreview = { request, response: result };
  $('decision-preview-summary').textContent = request.mode === 'manual'
    ? '预览文字已经可选中复制。确认会记录手动包已返回给你，不会替你发送；请自己决定是否复制并粘贴给 AI。'
    : `预览文字已经可选中复制。确认会登记给「${$('decision-client').selectedOptions[0].textContent}」的一次性领取授权并返回邀请。`;
  $('decision-preview-items').textContent = `本次勾选的编号和版本：${previewIdentity(result.items)}`;
  $('decision-preview-hash').textContent = `预览 SHA-256：${result.sha256}`;
  $('decision-preview-expiry').textContent = `预览有效期：${decisionValue(result.expires_in_seconds)} 秒。`;
  $('decision-preview-packet').textContent = result.packet;
  $('decision-preview-screen').hidden = false;
  $('decision-preview-screen').focus();
});

$('decision-preview-cancel').onclick = () => {
  invalidateDecisionPreview();
  $('decision-preview').focus();
};

$('decision-release').onclick = () => run(async () => {
  const shown = decisionPreview;
  if (!shown) throw new Error('请先预览当前勾选的完整内容。');
  // Selections, query, client and mode may have changed while an action was pending.
  // Refuse to release anything other than the exact request on the visible preview.
  if (JSON.stringify(decisionDisclosureRequest()) !== JSON.stringify(shown.request)) {
    invalidateDecisionPreview();
    throw new Error('分享条件已经改变，请重新生成预览。');
  }
  const response = await act('decision-release', { ...shown.request, sha256: shown.response.sha256 });
  if (selectedDecisionId !== shown.request.id || decisionPreview !== shown) {
    invalidateDecisionPreview();
    clearDecisionResult();
    tell('分享已提交；当前页面已切换。请刷新问题列表核对分享记录，勿重复确认。', 'error');
    return;
  }
  // A successful release is not repeated even if the follow-up list read fails.
  invalidateDecisionPreview();
  const manual = shown.request.mode === 'manual';
  const text = manual ? response.packet : response.invitation;
  const usable = Boolean(response.share_id)
    && response.mode === shown.request.mode
    && response.sha256 === shown.response.sha256
    && response.status === (manual ? 'delivered' : 'available')
    && typeof text === 'string' && text.length > 0
    && (!manual || text === shown.response.packet);
  $('decision-result-title').textContent = !usable ? '分享响应不完整，请核对记录'
    : manual ? '手动包已返回给你（尚未验证对外发送）' : '一次性领取授权已创建';
  $('decision-result-meta').textContent = `分享编号：${decisionValue(response.share_id)} · `
    + (!usable ? '状态待核对' : manual ? '状态：已生成，是否发给 AI 由你决定' : '状态：等待指定 AI 领取一次')
    + (manual ? '' : ` · 到期：${absolute(response.expires_at)}`);
  $('decision-result-text').value = usable ? text : '';
  $('decision-copy').disabled = !usable;
  $('decision-share-result').hidden = false;
  if (!usable) {
    $('decision-result-meta').textContent += '。服务器未返回与预览一致的文字；请勿再次确认分享，请刷新检查记录。';
    tell('服务器回复不完整；请刷新核对分享记录，勿重复提交。', 'error');
  } else {
    tell(manual ? '手动包已返回给你，本应用不会发送；请自行决定是否复制并发送给 AI。'
      : '一次性授权已创建。请只把邀请交给指定 AI；领取后不能收回。', 'ok');
  }
  $('decision-share-result').focus();
  try { await loadDecisions({ preserveResult: true }); }
  catch (error) { tell('分享后读取记录失败：' + error.message + '。请核对当前页面返回的内容，勿重复确认。', 'error'); }
});

$('decision-copy').onclick = () => run(async () => {
  if ($('decision-share-result').hidden || !$('decision-result-text').value)
    throw new Error('没有可复制的分享内容。请先预览并确认。');
  await copyText($('decision-result-text').value);
  tell('已复制。是否发送由你决定；请勿粘贴到非预期的地方。撤销不能收回已粘贴或领取的副本。', 'ok');
});

for (const form of document.querySelectorAll('.decision-record-form')) {
  form.onsubmit = event => {
    event.preventDefault();
    run(async () => {
      const id = selectedDecisionId;
      if (!decisionCurrent()) throw new Error('请先选择一个问题。');
      const content = form.querySelector('[name="content"]').value.trim();
      if (!content) throw new Error('请先写下要保存的内容。');
      const body = { id, kind: form.dataset.kind, content };
      if (body.kind === 'analysis') {
        const label = form.querySelector('[name="source_label"]').value.trim();
        if (label) body.source_label = label;
      }
      await act('decision-record', body);
      form.reset();
      await loadDecisions();
      tell({ analysis: 'AI 分析已单独保存。', choice: '你的选择已单独保存。',
        review: '事后回顾已单独保存。' }[body.kind], 'ok');
    });
  };
}

/* ── Import ─────────────────────────────────────────────────────────── */

let importPreview = null;

async function readImportFile(file) {
  if (!file) return;
  await ensureCategories();
  if (file.size > 1_000_000) {
    tell(`“${file.name}”有 ${bytes(file.size)}，太大了。请拆成几个较小的文件再导入。`, 'error');
    return;
  }
  const text = await file.text();
  if (text.length > 150_000) {
    tell(`“${file.name}”有 ${text.length.toLocaleString('zh-CN')} 字，超过 150,000 字上限。请拆分后再导入。`, 'error');
    return;
  }
  const preview = await act('import-preview', { filename: file.name, text });
  importPreview = preview;
  selectedId = null;
  renderImportPreview();
  tell(`已解析出 ${preview.rows.length} 条，确认后才会写入。`, 'ok');
}

/* Identical content is a duplicate; a shared title with different body is not. */
function trueDuplicate(row) {
  return Boolean(row && row.duplicate_of && row.duplicate_of.reason !== 'same_title');
}

function renderImportPreview() {
  const block = $('import-preview');
  if (!importPreview) { block.hidden = true; return; }
  block.hidden = false;
  const rows = importPreview.rows;
  const exact = rows.filter(r => trueDuplicate(r)).length;
  const sameTitle = rows.filter(r => r.duplicate_of && r.duplicate_of.reason === 'same_title').length;
  let summary = `来自「${importPreview.filename}」：共 ${rows.length} 条，`;
  if (exact) summary += `其中 ${exact} 条和已有内容完全相同，默认跳过，不会覆盖你改过的内容。`;
  else summary += '没有发现完全重复的内容。';
  if (sameTitle) summary += `另有 ${sameTitle} 条标题相同但正文不同，默认仍会导入。`;
  $('import-summary').textContent = summary;

  const list = clear($('import-rows'));
  for (const row of importPreview.rows) {
    const li = el('li', undefined, list);
    li.className = 'import-row';
    li.dataset.index = String(row.index);
    const head = el('div', undefined, li); head.className = 'head';
    el('strong', row.title, head);
    el('span', `${row.chars} 字`, head).className = 'hint';
    el('div', row.content, li).className = 'body';
    if (row.duplicate_of) {
      el('p', `⚠ ${row.duplicate_of.reason_text}：「${row.duplicate_of.title}」`, li).className = 'dup-note';
    }
    const controls = el('div', undefined, li); controls.className = 'controls';

    const actionLabel = el('label', '处理方式', controls);
    const action = el('select', undefined, actionLabel);
    const options = [['new', '新建一条'], ['skip', '跳过这条']];
    if (row.duplicate_of && !String(row.duplicate_of.id).startsWith('file-'))
      options.push(['replace', '替换原来的那条']);
    for (const [value, text] of options) {
      const option = el('option', text, action);
      option.value = value;
    }
    action.value = trueDuplicate(row) ? 'skip' : 'new';

    const categoryLabel = el('label', '分类', controls);
    const category = el('select', undefined, categoryLabel);
    for (const item of library.categories || []) {
      const option = el('option', item.name, category);
      option.value = item.id;
    }
    category.value = row.category;
    action.onchange = () => {
      li.classList.toggle('skipped', action.value === 'skip');
      category.disabled = action.value === 'skip';
    };
    li.classList.toggle('skipped', action.value === 'skip');
    category.disabled = action.value === 'skip';
  }
}

function collectDecisions() {
  const rows = [...$('import-rows').querySelectorAll('.import-row')];
  return rows.map(li => {
    const selects = li.querySelectorAll('select');
    const action = selects[0].value;
    const decision = { index: Number(li.dataset.index), action };
    if (action !== 'skip') decision.category = selects[1].value;
    const row = importPreview.rows.find(r => r.index === decision.index);
    if (action === 'replace' && row?.duplicate_of) decision.replace_id = row.duplicate_of.id;
    return decision;
  });
}

$('import-apply').onclick = () => run(async () => {
  if (!importPreview) return;
  const decisions = collectDecisions();
  if (!decisions.length) { tell('没有可以导入的内容。', 'error'); return; }
  const summary = await act('import-apply', { token: importPreview.token, decisions });
  importPreview = null;
  $('import-preview').hidden = true;
  await refresh();
  const parts = [`成功 ${summary.saved} 条`];
  if (summary.skipped) parts.push(`跳过 ${summary.skipped} 条`);
  if (summary.failed) parts.push(`失败 ${summary.failed} 条`);
  if (summary.failed) {
    tell(`导入完成：${parts.join('，')}。失败原因：${summary.failed_items[0].reason}`, 'error');
  } else {
    tell(`导入完成：${parts.join('，')}。可以在上下文库里看到它们。`, 'ok');
  }
  selectedId = null;
  page('library');
});

$('import-cancel').onclick = () => { importPreview = null; $('import-preview').hidden = true; tell('已取消，没有写入任何内容。', 'info'); };
$('import-all-new').onclick = () => {
  for (const li of $('import-rows').querySelectorAll('.import-row')) {
    const action = li.querySelector('select');
    action.value = 'new';
    action.dispatchEvent(new Event('change'));
  }
};
$('import-all-skip-dup').onclick = () => {
  for (const li of $('import-rows').querySelectorAll('.import-row')) {
    const action = li.querySelector('select');
    const row = importPreview.rows.find(r => r.index === Number(li.dataset.index));
    action.value = trueDuplicate(row) ? 'skip' : 'new';
    action.dispatchEvent(new Event('change'));
  }
};

$('import-file').onchange = event => {
  const file = event.target.files[0];
  // Reset so picking the same file again still fires: after an error the user's
  // natural retry is to choose the identical path.
  event.target.value = '';
  run(() => readImportFile(file));
};
{
  const drop = $('drop');
  for (const type of ['dragenter', 'dragover'])
    drop.addEventListener(type, event => { event.preventDefault(); drop.classList.add('over'); });
  for (const type of ['dragleave', 'drop'])
    drop.addEventListener(type, () => drop.classList.remove('over'));
  drop.addEventListener('drop', event => {
    event.preventDefault();
    run(() => readImportFile(event.dataTransfer.files[0]));
  });
}

async function renderImportHistory() {
  const block = $('import-history-block');
  const list = $('import-history');
  if (!block || !list) return;
  let data;
  try { data = await api('context/imports'); } catch { return; }
  block.hidden = !data.imports.length;
  clear(list);
  for (const record of data.imports) {
    const li = el('li', undefined, list);
    const summary = record.summary;
    el('span', `${record.filename}：成功 ${summary?.saved ?? '—'}，跳过 ${summary?.skipped ?? '—'}`
      + (summary?.failed ? `，失败 ${summary.failed}` : ''), li).className = 'what';
    el('span', relative(record.created_at), li).className = 'when';
  }
}

/* ── Export ─────────────────────────────────────────────────────────── */

let exportResult = null;

async function prepareExport() {
  if (!exportResult) {
    $('export-placeholder').hidden = false;
    $('export-placeholder').textContent = '还没有生成预览。选好上面几项后点“生成预览”，内容会显示在这里。';
    $('export-text').hidden = true;
  }
  // The picker is empty until the library arrives. Say so rather than showing a
  // blank box, and mark readiness so nothing acts on a half-loaded list.
  $('ex-list').dataset.ready = 'loading';
  clear($('ex-list')).append(el('li', '正在读取条目…'));
  await ensureCategories();
  try { await loadLibrary(); } catch { /* fall through */ }
  const box = clear($('ex-categories'));
  const used = (library.categories || []).filter(c => c.count > 0);
  for (const category of used) {
    const label = el('label', undefined, box);
    label.className = 'inline';
    const input = el('input', undefined, label);
    input.type = 'checkbox';
    input.value = category.id;
    input.checked = true;
    label.append(document.createTextNode(` ${category.name}（${category.count}）`));
  }
  renderExportPicker();
}

function renderExportPicker() {
  const filter = ($('ex-filter').value || '').trim().toLowerCase();
  const list = clear($('ex-list'));
  list.dataset.ready = 'ready';
  const items = (library.items || []).filter(entry =>
    !filter || (entry.title + entry.content + entry.tags.join(' ')).toLowerCase().includes(filter));
  if (!items.length) {
    el('li', '没有匹配的条目。', list).className = 'hint';
    return;
  }
  for (const entry of items) {
    const li = el('li', undefined, list);
    const label = el('label', undefined, li);
    const input = el('input', undefined, label);
    input.type = 'checkbox';
    input.value = entry.id;
    input.dataset.entry = '1';
    input.checked = true;
    el('span', entry.title, label);
    el('span', entry.category_name, label).className = 'pick-cat';
  }
}

function exportRequest() {
  const scope = document.querySelector('input[name=ex-scope]:checked').value;
  const mode = document.querySelector('input[name=ex-mode]:checked').value;
  const format = document.querySelector('input[name=ex-format]:checked').value;
  const body = { mode, format, history: $('ex-history').checked };
  if (scope === 'category') {
    body.categories = [...$('ex-categories').querySelectorAll('input:checked')].map(i => i.value);
    if (!body.categories.length) throw new Error('请至少选择一个分类。');
  } else if (scope === 'pick') {
    body.ids = [...$('ex-list').querySelectorAll('input:checked')].map(i => i.value);
    if (!body.ids.length) throw new Error('请至少勾选一条内容。');
  }
  return body;
}

/* Changing any option makes the shown preview describe the previous settings.
   Dropping it is better than letting someone copy stale content by mistake. */
function invalidateExport() {
  if (!exportResult) return;
  exportResult = null;
  $('export-text').hidden = true;
  $('export-text').textContent = '';
  $('export-warnings').hidden = true;
  $('export-summary').textContent = '';
  $('export-placeholder').hidden = false;
  $('export-placeholder').textContent = '选项已经改变，请重新点“生成预览”。';
}

$('export-build').onclick = () => run(async () => {
  exportResult = await act('export-build', exportRequest());
  $('export-text').textContent = exportResult.text;
  $('export-text').hidden = false;
  $('export-placeholder').hidden = true;
  $('export-summary').textContent =
    `共 ${exportResult.count} 条，${exportResult.chars.toLocaleString('zh-CN')} 字。`
    + (exportResult.count === 0 ? '当前选择里没有内容，导出文件会是空的。' : '');
  const warn = $('export-warnings');
  warn.hidden = !exportResult.warnings.length;
  clear(warn);
  if (exportResult.warnings.length) {
    el('strong', '导出前请确认', warn);
    for (const message of exportResult.warnings) el('p', message, warn);
  }
  tell('预览已生成。可以复制或下载了。', 'ok');
});

$('export-copy').onclick = () => run(async () => {
  if (!exportResult) throw new Error('请先点“生成预览”。');
  await copyText(exportResult.text);
  tell('已复制到剪贴板。粘贴到 ChatGPT、Claude 或别的模型即可。', 'ok');
});

$('export-download').onclick = () => run(async () => {
  if (!exportResult) throw new Error('请先点“生成预览”。');
  const stamp = new Date().toISOString().slice(0, 10);
  const extension = exportResult.format === 'json' ? 'json' : 'md';
  const name = `personal-context-${exportResult.mode}-${stamp}.${extension}`;
  const blob = new Blob([exportResult.text], {
    type: exportResult.format === 'json' ? 'application/json' : 'text/markdown',
  });
  const url = URL.createObjectURL(blob);
  const link = el('a');
  link.href = url;
  link.download = name;
  document.body.append(link);
  link.click();
  link.remove();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
  tell(`已下载 ${name}。`, 'ok');
});

for (const input of document.querySelectorAll('input[name=ex-scope]'))
  input.onchange = () => {
    const scope = input.value;
    $('ex-categories').hidden = scope !== 'category';
    $('ex-picker').hidden = scope !== 'pick';
    invalidateExport();
  };
for (const name of ['ex-mode', 'ex-format'])
  for (const input of document.querySelectorAll(`input[name="${name}"]`))
    input.onchange = invalidateExport;
$('ex-history').onchange = invalidateExport;
// Delegated: both containers are rebuilt whenever the library reloads.
$('ex-categories').addEventListener('change', invalidateExport);
$('ex-list').addEventListener('change', invalidateExport);
$('ex-filter').oninput = renderExportPicker;

async function copyText(text) {
  try {
    await navigator.clipboard.writeText(text);
    return true;
  } catch {
    const area = el('textarea');
    area.value = text;
    area.style.position = 'fixed';
    area.style.opacity = '0';
    document.body.append(area);
    area.select();
    const ok = document.execCommand('copy');
    area.remove();
    if (!ok) throw new Error('浏览器不允许自动复制。请在预览框里手动选中后按 Ctrl+C。');
    return true;
  }
}

/* ── Connected AI clients ───────────────────────────────────────────── */

const clientName = { codex: 'Codex', 'claude-code': 'Claude Code', nous: 'Nous' };
let preview = null;
// The connection whose verification box is open, and the connection the page's
// "看看是否读到了" asks about. Only a real connection id ever goes here: a
// preview is a config that has not been written yet, so a preview id must never
// become the target - it would name a connection the owner never confirmed.
let selectedClient = null;

const CATEGORY_LABELS = {
  'profile.preferred_name': '称呼',
  'profile.response_detail': '希望 AI 怎么回答',
  'profile.language': '习惯用什么语言',
  'profile.background': '我的背景',
  'profile.occupation': '我的工作',
  'profile.skills': '我会什么',
  'profile.work_habits': '做事方式',
  'profile.interests': '我的兴趣',
  'profile.goals': '长远想做什么',
  'profile.current_needs': '最近需要什么',
};

function buildCategoryCheckboxes() {
  const box = clear($('categories'));
  for (const [key, label] of Object.entries(CATEGORY_LABELS)) {
    const wrapper = el('label', undefined, box);
    const input = el('input', undefined, wrapper);
    input.type = 'checkbox';
    input.value = key;
    // 默认一个都不选：授权必须是所有者明确勾选的结果，而不是界面预设的「全部」。
    input.checked = false;
    wrapper.append(document.createTextNode(' ' + label));
  }
  const start = el('p', '默认一个都不选。只勾选你愿意让它了解的类别；没勾选的类别它读不到。', box);
  start.className = 'hint';
  start.style.gridColumn = '1 / -1';
  const note = el('p', '自定义分类的笔记不会被 AI 读到。', box);
  note.className = 'hint';
  note.style.gridColumn = '1 / -1';
}

function verificationTone(stateName) {
  return { read_this_round: 'ok', config_written: 'warn', not_read: 'info',
           round_closed: 'info' }[stateName] || 'info';
}

function fillVerification(box, verification) {
  clear(box);
  if (!verification) {
    box.className = 'callout info';
    el('p', '还没有本轮验证信息。请先完成一次连接确认。', box);
    return;
  }
  // Labels and hints come from the server so the page and the tests share one
  // source of truth. Nothing here reads a credential or judges answer quality.
  box.className = 'callout ' + verificationTone(verification.state);
  const head = el('p', undefined, box);
  el('strong', verification.label, head);
  el('p', verification.detail, box);
  el('p', verification.stuck_at, box).className = 'hint';
  if (verification.hints && verification.hints.length) {
    const list = el('ul', undefined, box);
    for (const hint of verification.hints) el('li', hint, list);
  }
}

function showVerification(client) {
  const box = $('verify-status');
  box.hidden = false;
  fillVerification(box, client?.verification);
  $('verify-step').hidden = false;
  $('verify-step').scrollIntoView({ behavior: 'smooth', block: 'center' });
}

function renderClients() {
  const out = clear($('client-list'));
  const active = (state.clients || []).filter(c => !c.revoked && c.project === null);
  // The verification box and "看看是否读到了" both follow `selectedClient`. A
  // revoke from this page clears it, but a revoke from “AI 读取” (or any other
  // refresh that drops the connection) used to leave the old id in place: the
  // box kept showing a finished verdict, and the next check refused to answer
  // even when exactly one active connection remained. Drop a target that is no
  // longer an active connection whenever the card list is rebuilt.
  if (selectedClient && !active.some(c => c.id === selectedClient)) {
    selectedClient = null;
    $('verify-step').hidden = true;
  }
  if (!active.length) {
    el('p', '还没有 AI 能读到你的上下文。点下面的“添加一个 AI”开始。', out).className = 'hint';
  }
  for (const client of active) {
    const card = el('article', undefined, out);
    el('strong', clientName[client.name] || client.name, card);
    const verifyBox = el('div', undefined, card);
    fillVerification(verifyBox, client.verification);
    const detail = el('details', undefined, card);
    el('summary', '它最近做了什么', detail);
    const dl = el('dl', undefined, detail); dl.className = 'kv';
    const put = (key, value) => { el('dt', key, dl); el('dd', value, dl); };
    put('上次读取', absolute(client.last_read_at));
    put('上次记住新内容', absolute(client.last_saved_at));
    put('上次检查', absolute(client.review?.last_checked_at));
    put('检查结果', {
      saved: '已保存', pending: '有待确认的内容', failed: '提交失败', no_changes: '已检查，没有新增',
    }[client.review?.last_status] || '尚未执行');
    const actions = el('div', undefined, detail); actions.className = 'actions';
    const verify = el('button', '试试它是否认识我', actions);
    verify.onclick = () => {
      selectedClient = client.id;
      showVerification(client);
    };
    const stop = el('button', '不再让它读取', actions);
    stop.className = 'danger';
    stop.onclick = () => run(async () => {
      const yes = await confirmAction({
        title: `停止让 ${clientName[client.name] || client.name} 读取？`,
        body: '以后可以重新连接。已经写进它对话里的内容不会因此消失。',
        confirm: '停止读取', danger: true,
      });
      if (!yes) return;
      await act('revoke', { id: client.id });
      await refresh();
      // The verification box belonged to the connection that may no longer
      // read anything. Drop it instead of leaving a verdict the next "看看是否
      // 读到了" would have to refuse to answer for.
      if (selectedClient === client.id) {
        selectedClient = null;
        $('verify-step').hidden = true;
      }
      tell('已停止。', 'ok');
    });
  }
  for (const option of $('client').options)
    option.disabled = active.some(c => c.name === option.value);
  if ($('client').selectedOptions[0]?.disabled) {
    const available = [...$('client').options].find(o => !o.disabled);
    if (available) $('client').value = available.value;
  }
  $('add-agent').hidden = ![...$('client').options].some(o => !o.disabled);
}

$('connect-preview').onclick = () => run(async () => {
  const categories = [...$('categories').querySelectorAll('input:checked')].map(i => i.value);
  if (!categories.length) throw new Error('请至少勾选一个允许它了解的类别。');
  preview = await act('connect-preview', {
    client: $('client').value, can_write: $('can-write').checked, categories,
  });
  // No `selectedClient` here: the preview names a connection that does not
  // exist until the owner confirms it, and pointing the box (and the next
  // "看看是否读到了") at that unconfirmed id would either lose the connection
  // whose verification area is open or silently retarget it to whatever single
  // connection happens to be active.
  $('connection-preview').hidden = false;
  $('preview-summary').textContent = `将在你的电脑上更新：${preview.target}。`
    + (preview.replaces_personal_context
      ? '已有同名设置；确认后会先留一份原设置，再换成新的。'
      : '其他设置会保留，也会先留一份备份。');
  $('config-preview').textContent = preview.content;
  $('connect-apply').disabled = false;
});

function invalidatePreview() {
  // Drop only the unfinished preview. `selectedClient` still names the
  // connection whose verification box is open (or was last written), so
  // "看看是否读到了" keeps asking about that connection when the owner
  // tweaks the add-AI form afterwards.
  preview = null;
  $('connection-preview').hidden = true;
}
$('client').onchange = invalidatePreview;
$('categories').onchange = invalidatePreview;
$('can-write').onchange = invalidatePreview;

$('connect-apply').onclick = () => run(async () => {
  if (!preview) throw new Error('请先点“下一步：看看会改什么”。');
  // The connection being written is the one this preview belongs to, and its id
  // is pinned before the first await. `selectedClient` follows the card the
  // owner clicked last ("试试它是否认识我"), so reading it after the write would
  // let another connection's old success pose as this round's result.
  const previewId = preview.client_id;
  const result = await act('connect-apply', { preview_id: preview.preview_id });
  const appliedId = result.client_id || previewId;
  // Always keep the backup id from a successful write - even when recording the
  // round in the database failed - so the owner can still restore the file.
  if (result.backup_id) $('config-backup').value = result.backup_id;
  $('connect-apply').disabled = true;
  await refresh();
  if (appliedId) selectedClient = appliedId;
  const client = state.clients.find(c => c.id === appliedId);
  showVerification(client || { verification: result.verification });
  if (result.round_record_failed) {
    tell('已连接，但本轮验证记录没写上。配置已经更新；下面的备份编号仍可用来找回原设置。', 'warn');
  } else {
    tell('已连接。先把下面这个 AI 完全退出再重新打开，把下面那段话发给它试试。', 'ok');
  }
});

$('copy').onclick = () => run(async () => {
  await copyText($('prompt').value);
  tell('已复制。到 AI 的聊天框粘贴并发送。', 'ok');
});
$('check').onclick = () => run(async () => {
  // Pin the connection this click is about *before* the first await. `refresh()`
  // takes a round trip, and while it runs the owner can click another card's
  // "试试它是否认识我", which repoints `selectedClient`. Reading it after the
  // await would then answer for a connection they did not ask about.
  const targetId = selectedClient;
  await refresh();
  let client = state.clients.find(c => c.id === targetId && !c.revoked && c.project === null);
  if (!client && targetId) {
    // The connection whose box is open is gone. Falling back to another
    // connection here would present a different connection's read as the
    // answer to this click, so say so and let the owner pick a card again.
    throw new Error('这个连接已经不在了。请在下面重新点“试试它是否认识我”，再检查是否读到了。');
  }
  // Prefer the round-scoped verification over a bare last_read_at: an old read
  // must not look like a successful test of the config just written.
  if (!client) {
    const active = (state.clients || []).filter(c => !c.revoked && c.project === null);
    if (active.length === 1) {
      selectedClient = active[0].id;
      client = active[0];
    } else {
      throw new Error('请先在连接卡片里点“试试它是否认识我”，再检查是否读到了。');
    }
  }
  // The box now shows this connection, so the page's target follows the box.
  selectedClient = client.id;
  showVerification(client);
});
$('config-restore').onclick = () => run(async () => {
  const restored = await act('restore-config', { backup_id: $('config-backup').value });
  await refresh();
  const clientId = restored.client_id;
  if (clientId) selectedClient = clientId;
  if (clientId && restored.verification) {
    const client = state.clients.find(c => c.id === clientId);
    showVerification(client || { verification: restored.verification });
  }
  if (clientId) {
    tell('已找回原来的设置。本轮验证已结束；要重新验证，请先点“不再让它读取”，再重新添加并确认连接。', 'ok');
  } else {
    tell('已找回原来的设置。但本轮验证记录没对上，请在连接卡片里确认状态。', 'warn');
  }
});

/* ── External sources ───────────────────────────────────────────────── */

const stateLabel = value => ({
  running: '正在检查新资料',
  not_observed: '暂时没在检查；请确认启动窗口还开着',
  ok: '最近更新过', partial: '只有一部分可用', stale: '资料可能不是最新的',
  pending: '还在等待更新', blocked: '需要重新登录或调整权限', disabled: '已关闭',
  not_checked: '还没检查过', credential_unavailable: '登录信息不可用',
  unauthorized_or_unavailable: '没有读取权限，或找不到这部分内容',
  check_failed: '这次没能连上', retry_later: '稍后再试',
}[value] || '尚未确认');

/* 来源状态要说真话：同步失败、来源不可访问、文件被删除是三件不同的事。 */
const SOURCE_PROBLEMS = {
  localdir_root_missing: '找不到这个文件夹（可能被移动、改名，或所在设备没连上）。为安全起见已暂停向 AI 提供这份资料；没有删除任何东西。文件夹回来后，点「检查有没有新资料」。',
  localdir_root_changed: '这个文件夹的位置现在指向了别处（被换成了快捷方式或联接）。为安全起见已停止读取。',
  localdir_unreadable: '文件夹里有读不了的位置，这次没法确认资料是否完整，已暂停提供；没有删除任何东西。',
  localdir_root_must_be_absolute: '文件夹需要填写完整路径。',
  platform_retry: '服务暂时不可用，稍后会自动重试。',
  restore_requires_authorization: '这是从备份恢复的来源，需要你重新授权后才会继续提供。',
};

function sourceProblem(source) {
  if (!source.error || source.status === 'ok') return '';
  if (SOURCE_PROBLEMS[source.error]) return SOURCE_PROBLEMS[source.error];
  if (String(source.error).startsWith('sync_error_'))
    return '最近一次检查没有成功（这不是资料被删除）。'
      + (source.kind === 'localdir'
        ? '在确认之前已暂停向 AI 提供这份资料，稍后会自动重试。'
        : '页面显示的仍是上次存到本机的资料。');
  return '';
}

function sourceState(source) {
  if (source.kind === 'localdir' && source.status === 'blocked') return '已暂停：文件夹不可访问';
  if (source.kind === 'localdir' && source.status === 'pending' && source.error)
    return '已暂停：上次检查没成功，会自动重试';
  return stateLabel(source.status);
}

function sourceHelp() {
  const kind = $('source-kind').value;
  $('ranges-label').textContent = { github: '要读哪些仓库？', qq: '要读哪些邮件文件夹？', feishu: '要读哪一份内容？' }[kind];
  $('secret-label').textContent = {
    github: 'GitHub 读取钥匙', qq: 'QQ 邮箱授权码（不是登录密码）', feishu: '飞书应用钥匙（App Secret）',
  }[kind];
  $('email-label').hidden = kind !== 'qq';
  $('module-label').hidden = kind !== 'feishu';
  $('app-id-label').hidden = kind !== 'feishu';
  $('source-secret').value = '';
  $('source-help').textContent = {
    github: '只读取你写在下面的仓库。可以粘贴仓库网页地址；多个仓库用逗号隔开。',
    qq: '只读取你写在下面的文件夹。只想读收件箱就填 INBOX；多个文件夹用逗号隔开。',
    feishu: '先选文档、日历或会话，再填写对应内容的编号。能读到什么还取决于飞书给应用的权限。',
  }[kind];
  $('source-ranges').placeholder = {
    github: '例如：https://github.com/你的名字/仓库名',
    qq: '例如：INBOX',
    feishu: '填写文档、日历或会话的编号；多个用逗号隔开',
  }[kind];
  $('source-where').textContent = {
    github: '在 GitHub 的 Settings → Developer settings → Personal access tokens 创建一把细粒度钥匙。只选准备读取的仓库，只给 Metadata、Contents、Issues、Pull requests 的读取权限。',
    qq: '登录 QQ 邮箱网页，在设置中开启 IMAP 并生成授权码。这里填授权码，不填邮箱登录密码。',
    feishu: '在飞书开放平台创建应用，找到 App ID 和 App Secret。给应用开通所选内容的读取权限，并把对应内容分享给应用。',
  }[kind];
}
$('source-kind').onchange = sourceHelp;

function credentialFor(kind) {
  if (kind === 'github') return { token: $('source-secret').value };
  if (kind === 'qq') return { authorization_code: $('source-secret').value };
  return { app_id: $('source-app-id').value, app_secret: $('source-secret').value };
}

function renderSources() {
  const out = clear($('source-list'));
  const collections = state.sources?.collections || [];
  if (!collections.length) {
    el('p', '还没有加入应用资料。可以以后再做，现在就能先用上下文库。', out).className = 'hint';
    return;
  }
  const info = el('details', undefined, out);
  el('summary', '资料更新有没有在运行？', info);
  el('p', '这里只查看本机状态，不会现场登录应用。' + stateLabel(state.sources?.worker?.status), info).className = 'hint';
  for (const source of collections) {
    const card = el('article', undefined, out);
    card.dataset.sourceId = source.id;
    el('strong', source.label, card);
    el('p', (source.kind === 'imported' ? '你自己加入的文件' : '你选的内容：' + source.collection)
      + ' · ' + sourceState(source), card).className = 'hint';
    const problem = sourceProblem(source);
    if (problem) el('p', problem, card).className = 'callout warn';
    const detail = el('details', undefined, card);
    el('summary', '查看范围、连接和 AI 权限', detail);
    el('p', '上次成功检查资料：' + absolute(source.last_success), detail).className = 'hint';
    const actions = el('div', undefined, detail); actions.className = 'actions';
    if (source.kind !== 'imported') {
      const diagnose = el('button', '现在试试能否连接', actions);
      diagnose.onclick = () => run(async () => {
        const result = await act('source-diagnose', { source: source.id });
        tell(result.checks.map(c => `${c.collection}：${stateLabel(c.status)}`).join('；'), 'info');
        await refresh();
      });
      const sync = el('button', '检查有没有新资料', actions);
      sync.onclick = () => run(async () => {
        await act('source-sync', { source: source.id });
        tell('已安排检查。检查完成前，页面显示的仍是上次存到本机的资料。', 'info');
      });
    }
    for (const client of (state.clients || []).filter(c => !c.revoked && c.project === null)) {
      const name = clientName[client.name] || client.name;
      const canRead = (source.readers || []).includes(client.id);
      el('p', `${name}：${canRead ? '已允许读取' : '尚未允许读取'}`, detail).className = 'hint';
      const toggle = el('button', canRead ? `不再让 ${name} 读` : `允许 ${name} 读这份资料`, actions);
      toggle.onclick = () => run(async () => {
        await act('source-grant', {
          client: client.id, source: source.id, collection: source.collection, enabled: !canRead,
        });
        await refresh();
        tell(canRead ? `已停止向 ${name} 提供这份资料。` : `已允许 ${name} 读取这份资料。`, 'ok');
      });
    }
  }
}

$('source-configure').onclick = () => run(async () => {
  const kind = $('source-kind').value;
  try {
    const result = await act('source-configure', {
      kind, label: $('source-label').value, ranges: $('source-ranges').value,
      credential: credentialFor(kind), email: $('source-email').value,
      module: $('source-module').value,
    });
    await refresh();
    $('add-source').open = false;
    tell('这个应用已保存。下一步在下方试试能否连接；AI 目前还不能读它。', 'ok');
    return result;
  } finally {
    $('source-secret').value = '';
  }
});

/* ── Settings ───────────────────────────────────────────────────────── */

async function renderSettings() {
  // The review queue belongs to this page. It used to be painted only by
  // refresh(), so opening Settings on a fresh load showed an empty list while
  // proposals were waiting - the user had to press 刷新 to discover them.
  renderPending();
  await renderCategories();
  renderAudit();
  let overview;
  try { overview = await api('overview'); } catch { return; }
  const kv = clear($('set-storage'));
  const put = (key, value) => { el('dt', key, kv); el('dd', value, kv); };
  put('数据目录', overview.storage.path);
  put('占用空间', `${bytes(overview.storage.bytes)}（${overview.storage.file_count} 个文件）`);
  put('上下文总数', `${overview.total} 条`);
  $('foot-path').textContent = '数据目录：' + overview.storage.path;

  const build = state.build || {};
  const bkv = clear($('set-build'));
  const bput = (key, value) => { el('dt', key, bkv); el('dd', value, bkv); };
  bput('产品', build.product || 'Personal Context');
  bput('开发阶段', build.stage || '—');
  bput('构建提交', build.commit || '—');
  bput('前端资源', build.frontend || '—');
  bput('数据库 Schema', build.schema
    ? `memory ${build.schema.memory} · bus ${build.schema.bus} · decision ${build.schema.decision}`
    : '—');
  bput('运行模式', build.test_mode ? '隔离测试模式（数据在临时测试目录）' : '普通本地数据目录');
  bput('数据目录类型', build.data_dir_kind || '—');

  // 导出已并入「设置 → 数据管理」：进入设置时准备好导出条目选择器。
  updateView(prepareExport);
}

/* ── Operation history ─────────────────────────────────────────────── */

// Both tables store metadata only; never memory content, evidence or
// credentials. Rendered rows are joined by time and capped at the newest 40.
let auditRead = 0;

async function renderAudit() {
  const read = ++auditRead;
  const list = $('audit-list');
  if (!list) return;
  $('audit-loading').hidden = false;
  $('audit-error').hidden = true;
  let data;
  try { data = await api('audit'); }
  catch (error) {
    if (read === auditRead) {
      $('audit-error').textContent = '读取操作记录失败：' + error.message + '。';
      $('audit-error').hidden = false;
    }
    return;
  } finally {
    if (read === auditRead) $('audit-loading').hidden = true;
  }
  if (read !== auditRead) return;
  const rows = [];
  for (const row of data.config || []) {
    rows.push({ at: row.at, who: '你本人',
                what: configActionLabel(row.operation, row.target) });
  }
  for (const row of data.access || []) {
    rows.push({ at: row.at, who: row.client,
                what: (row.allowed ? '读取' : '被拒绝：') + agentActionLabel(row.operation)
                      + (row.allowed ? '' : `（${row.detail || ''}）`) });
  }
  rows.sort((a, b) => (a.at < b.at ? 1 : a.at > b.at ? -1 : 0));
  const out = clear(list);
  $('audit-empty').hidden = rows.length > 0;
  for (const row of rows.slice(0, 40)) {
    const item = el('li', undefined, out);
    el('span', `${relative(row.at)} · ${row.who}：${row.what}`, item);
  }
}

function configActionLabel(operation, target) {
  const labels = {
    'client:connect': '连接了一个 AI',
    'client:revoke': '撤销了一个 AI 连接',
    'client:policy': '设置了 AI 的类别权限',
    'review:accept': '批准了一条记忆建议',
    'review:reject': '驳回了一条记忆建议',
    'memory:delete': '删除了一条记忆',
    'entry:deny': '对某个 AI 隐藏了一条记忆',
    'entry:allow': '恢复了某个 AI 对一条记忆的可见性',
    'rules:block': '添加了不记录规则',
    'rules:unblock': '取消了不记录规则',
    'source:grant': '给 AI 授权了一个资料来源',
    'source:revoke': '收回了 AI 的资料来源授权',
    'backup': '保存了一份备份',
    'restore': '从备份恢复',
    'migration:apply': '迁移了旧版资料来源',
  };
  return labels[operation] || operation;
}

function agentActionLabel(operation) {
  return operation
    ? operation.replace('context_', '').replace('bus_', '来源')
        .replace('decision_claim_packet', '领取了一次决策包')
        .replace('get_', '获取').replace('list_', '列出').replace('_', ' ')
    : '未知操作';
}

function renderPending() {
  const out = clear($('pending-list'));
  const groups = new Map();
  for (const item of state.pending || []) {
    const key = JSON.stringify(item.entries);
    if (!groups.has(key)) groups.set(key, []);
    groups.get(key).push(item);
  }
  if (!groups.size) {
    el('p', '这里暂时没有需要你处理的内容。', out).className = 'hint';
    return;
  }
  for (const group of groups.values()) {
    const item = group[0];
    const card = el('article', undefined, out);
    el('strong', 'AI 想记住这些，你同意吗？', card);
    const why = el('details', undefined, card);
    el('summary', '为什么要问你？', why);
    el('p', item.reason || 'AI 还不能确定这件事，请你看过理由再决定。', why);
    for (const entry of item.entries) {
      // Say what is being asked for. A removal is a different decision from an
      // edit, and the card has to make that obvious before anything else.
      const kind = entry.removal ? '建议删除'
        : (entry.replaces && entry.replaces.content !== entry.content) ? '建议修改' : '建议新增';
      const heading = el('p', undefined, card);
      el('span', kind, heading).className = 'badge ' + (entry.removal ? 'state' : 'fact');
      heading.append(document.createTextNode(
        ' ' + (CATEGORY_LABELS[entry.fact_key] || '补充认识')));
      // Show what would change, not just what is proposed: a conflicting
      // suggestion is impossible to judge without the current wording beside it.
      if (entry.removal) {
        const box = el('div', undefined, card);
        box.className = 'compare';
        el('small', '将被移除的内容', box);
        el('blockquote', (entry.replaces || {}).content || '（这条记忆）', box);
      } else if (entry.replaces && entry.replaces.content !== entry.content) {
        const before = el('div', undefined, card);
        before.className = 'compare';
        el('small', '现在的说法', before);
        el('blockquote', entry.replaces.content, before);
        el('small', '建议改成', before);
        el('blockquote', entry.content, before);
      } else {
        const box = el('div', undefined, card);
        box.className = 'compare';
        el('small', '批准后会加入这个类别', box);
        el('blockquote', entry.content, box);
      }
      el('small', `由「${item.actor_name || '某个 AI'}」提出 · ${relative(item.created_at)}`
        + ` · 依据：${entry.evidence || '没有说明'}`, card).className = 'hint';
    }
    const actions = el('div', undefined, card); actions.className = 'actions';
    const yes = el('button', '对，记住这些', actions); yes.className = 'primary';
    yes.onclick = () => run(async () => {
      await act('review', { id: item.id, revision: item.current_revision, accept: true });
      await refresh();
      tell('已记住。', 'ok');
    });
    const no = el('button', '不对，别记', actions);
    no.onclick = () => run(async () => {
      await act('review', { id: item.id, revision: item.current_revision, accept: false });
      await refresh();
      tell('已拒绝，没有写入。', 'ok');
    });
  }
}

function renderRules() {
  const list = clear($('rule-list'));
  if (!state.rules?.length) {
    el('p', '还没有设置任何拦截规则。', list).className = 'hint';
    return;
  }
  for (const rule of state.rules) {
    const row = el('p', undefined, list);
    el('span', [CATEGORY_LABELS[rule.category] || rule.category || '', rule.keyword || '']
      .filter(Boolean).join(' · '), row);
    const undo = el('button', '以后可以记了', row);
    undo.className = 'small';
    undo.onclick = () => run(async () => {
      await act('unblock', { id: rule.id });
      await refresh();
      tell('已取消这条规则。', 'ok');
    });
  }
}

async function renderCategories() {
  const list = $('category-list');
  if (!list) return;
  clear(list);
  const categories = await ensureCategories();
  if (!categories.length) {
    el('p', '正在读取分类…', list).className = 'hint';
    return;
  }
  for (const category of categories) {
    const row = el('div', undefined, list);
    row.className = 'inline';
    row.style.display = 'flex';
    row.style.width = '100%';
    row.style.margin = '0 0 6px';
    const name = el('span', category.name, row);
    name.style.flex = '1';
    el('span', category.builtin ? '系统分类' : '自定义', row).className = 'tag';
    el('span', `${category.count || 0} 条`, row).className = 'hint';
    if (!category.builtin) {
      const rename = el('button', '改名', row);
      rename.className = 'small';
      rename.onclick = () => run(async () => {
        const value = await promptAction({
          title: '给分类改个名字', label: '新的分类名称', value: category.name,
        });
        if (!value || value === category.name) return;
        await act('category-rename', { id: category.id, name: value });
        forgetCategories();
        await refresh();
        tell('分类已改名。', 'ok');
      });
      const remove = el('button', '删除', row);
      remove.className = 'small danger';
      remove.onclick = () => run(async () => {
        const yes = await confirmAction({
          title: `删除分类「${category.name}」？`,
          body: category.count ? '这个分类下还有内容，需要先移走或删除它们。' : '这个分类下没有内容。',
          confirm: '删除', danger: true,
        });
        if (!yes) return;
        await act('category-delete', { id: category.id });
        forgetCategories();
        await refresh();
        tell('分类已删除。', 'ok');
      });
    }
  }
  const select = $('block-category');
  clear(select);
  el('option', '不限类别，只按下方的词拦截', select).value = '';
  for (const [key, label] of Object.entries(CATEGORY_LABELS)) el('option', label, select).value = key;
}

$('block').onclick = () => run(async () => {
  await act('block', { category: $('block-category').value || null, keyword: $('block-keyword').value });
  $('block-keyword').value = '';
  await refresh();
  tell('已记下：以后遇到这类内容会拦住。以前记住的内容需要单独删除。', 'ok');
});
$('category-add').onclick = () => run(async () => {
  const name = $('category-new').value.trim();
  if (!name) throw new Error('请先填写分类名称。');
  await act('category-add', { name });
  $('category-new').value = '';
  forgetCategories();
  await refresh();
  tell('分类已添加。', 'ok');
});

$('backup').onclick = () => run(async () => {
  const result = await act('backup', { path: $('backup-path').value });
  tell('备份已保存在：' + result.path, 'ok');
});
$('restore').onclick = () => run(async () => {
  const result = await act('restore', { archive: $('restore-path').value, destination: $('restore-destination').value });
  tell('资料已找回到 ' + result.path + '。请从那个新文件夹启动，再重新连接 AI 和应用。', 'ok');
});
$('migration-preview').onclick = () => run(async () => {
  const result = await act('migration-preview', { path: $('migration-path').value });
  const list = clear($('migration-list'));
  for (const source of result.sources) {
    const label = el('label', undefined, list);
    label.className = 'inline';
    const input = el('input', undefined, label);
    input.type = 'checkbox';
    input.value = source.id;
    label.append(document.createTextNode(` ${source.label}（${source.count} 条）`));
  }
  $('migration-apply').disabled = false;
});
$('migration-apply').onclick = () => run(async () => {
  const sources = [...$('migration-list').querySelectorAll('input:checked')].map(i => i.value);
  await act('migration-apply', { path: $('migration-path').value, sources });
  await refresh();
  tell('旧资料已复制过来。请重新连接应用；AI 不会自动获得这些资料的读取权。', 'ok');
});

/* ── Global wiring ──────────────────────────────────────────────────── */

for (const button of document.querySelectorAll('#nav [data-page]'))
  button.onclick = () => page(button.dataset.page);
for (const button of document.querySelectorAll('[data-goto]'))
  button.onclick = () => {
    const target = button.dataset.goto;
    page(target);
    if (button.dataset.new) run(() => openEditor(null));
    // 跨页跳转可以顺带滚到目标区块（例如总览的“导出给 AI” → 设置的数据管理）。
    if (button.dataset.focus) {
      const focus = $(button.dataset.focus);
      if (focus) focus.scrollIntoView({ block: 'start' });
    }
  };

$('refresh').onclick = () => run(async () => { await refresh(); tell('已刷新。', 'ok'); });
$('logout').onclick = () => run(async () => {
  await api('logout', {});
  location.reload();
});
$('login-button').onclick = () => run(async () => {
  const file = $('login-file').files[0];
  if (!file) throw new Error('请先选择 admin-login.key');
  csrf = (await api('login', { secret: await file.text() })).csrf;
  $('login-file').value = '';
  await enter();
});

document.addEventListener('keydown', event => {
  if (event.key === 'Escape' && $('editor').open) { $('editor').close(); return; }
  const typing = /^(INPUT|TEXTAREA|SELECT)$/.test(document.activeElement.tagName);
  if (event.key === '/' && !typing && currentPage === 'library') {
    event.preventDefault();
    $('lib-search').focus();
  }
});

buildCategoryCheckboxes();
sourceHelp();

run(async () => {
  try {
    const probe = await api(launchTicket ? 'login' : 'session',
      launchTicket ? { ticket: launchTicket } : undefined);
    csrf = probe.csrf;
    if (!csrf) return;   // Not logged in; the login panel is already on screen.
    await enter();
    await ensureCategories();
    page(currentPage);
  } catch (error) {
    if (launchTicket) tell(error.message, 'error');
  }
});

/* ── AI 写入（collect） ───────────────────────────────────────────── */

const SAMPLE_REPORT = JSON.stringify({
  protocol: 'personal-context/memory-report', version: 1,
  agent: { name: 'claude-code', session: 'alpha-demo' },
  reports: [{
    operation: 'create', category: 'profile.skills',
    content: '用户开始学习 Rust，正在读官方书第一章。',
    evidence: '用户在本轮对话中说明了当前学习方向',
    reason: '这是稳定的长期学习内容，不是一次性问题',
    confidence: 'stated', tags: ['学习'],
  }],
}, null, 2);

function pendingBatchCount() {
  return new Set((state.pending || []).map(p => JSON.stringify(p.entries))).size;
}

function updateCollectPendingCount() {
  $('collect-pending-count').textContent = String(pendingBatchCount());
}

function renderCollect() {
  updateCollectPendingCount();
  $('collect-mode').onchange = () => {
    $('collect-window-field').hidden = $('collect-mode').value !== 'scheduled';
  };
  $('collect-mode').dispatchEvent(new Event('change'));
}

$('collect-generate').onclick = () => run(async () => {
  const result = await act('collection-prompt', {
    mode: $('collect-mode').value === 'scheduled' ? 'scheduled' : 'manual',
    client: $('collect-client').value,
    window_hours: Number($('collect-window').value || 24),
  });
  if (!result.prompt) throw new Error('服务没有返回提示词，请重试。');
  $('collect-prompt').value = result.prompt;
  $('collect-copy-result').textContent = '已生成。复制后贴给你选择的 AI；定时方式只是提示词，本版本不会替你执行调度。';
});

$('collect-copy').onclick = () => run(async () => {
  const text = $('collect-prompt').value.trim();
  if (!text) throw new Error('请先生成提示词。');
  await copyText(text);
  $('collect-copy-result').textContent = '已复制到剪贴板。';
});

$('collect-fill-sample').onclick = () => { $('collect-report').value = SAMPLE_REPORT; };

/* AI 记忆报告也可以直接选文件；内容先填进输入框，核对后仍走同一审核入口。 */
$('collect-report-file').onchange = event => {
  const file = event.target.files[0];
  // 重选同一个文件时仍然触发 onchange。
  event.target.value = '';
  if (!file) return;
  run(async () => {
    if (file.size > 1_000_000) {
      tell(`「${file.name}」有 ${bytes(file.size)}，太大。请直接粘贴报告内容，或拆分成小文件。`, 'error');
      return;
    }
    $('collect-report').value = await file.text();
    tell(`已读入「${file.name}」。请核对内容后点“导入并检查”；格式正确不等于事实准确。`, 'info');
  });
};

$('collect-import').onclick = () => run(async () => {
  const text = $('collect-report').value.trim();
  if (!text) throw new Error('请先粘贴 AI 返回的报告。');
  const result = await act('memory-report-import', { text });
  $('collect-report').value = '';
  $('collect-import-result').textContent =
    `已进入待审核队列：${result.accepted} 条，来自 ${result.agent || '报告'}。` +
    '格式正确不等于事实准确，请逐条审核。';
  await refresh();
  updateCollectPendingCount();
  tell('报告已进入审核队列。', 'ok');
});

/* ── AI 读取（access） ───────────────────────────────────────────── */

let accessData = null;
let accessSelectedId = null;

async function loadAccess() {
  accessData = await api('access');
  if (!accessSelectedId || !accessData.clients.some(c => c.id === accessSelectedId))
    accessSelectedId = (accessData.clients.find(c => c.profile && !c.revoked) || {}).id || null;
}

async function renderAccess() {
  $('access-error').hidden = true;
  $('access-loading').hidden = false;
  $('access-body').hidden = true;
  try {
    await loadAccess();
    library = await api('context?limit=10000');
  } catch (error) {
    $('access-loading').hidden = true;
    $('access-error').textContent = '读取权限数据失败：' + error.message + '。请刷新重试。';
    $('access-error').hidden = false;
    return;
  }
  $('access-loading').hidden = true;
  $('access-body').hidden = false;
  renderAccessClients();
  renderAccessDetail();
}

function renderAccessClients() {
  const list = clear($('access-clients'));
  for (const client of accessData.clients) {
    if (!client.profile) continue;
    const li = el('li', undefined, list);
    const button = el('button', undefined, li);
    button.type = 'button';
    button.className = 'lib-item';
    button.setAttribute('aria-current', String(client.id === accessSelectedId));
    el('span', client.name, button).className = 'title';
    el('p', client.revoked ? '已撤销'
      : !client.policy.categories.length ? '尚未授权任何内容 · 读不到任何资料'
      : `可读 ${client.policy.categories.length} 类` + (client.policy.can_write ? ' · 可补充' : ' · 只读'),
      button).className = 'hint';
    button.onclick = () => { accessSelectedId = client.id; renderAccessClients(); renderAccessDetail(); };
  }
  if (!accessData.clients.some(c => c.profile)) {
    el('p', '还没有连接任何 AI。请先到「连接」页连接一个。', list).className = 'hint';
  }
}

function renderAccessDetail() {
  const box = clear($('access-detail'));
  const client = accessData.clients.find(c => c.id === accessSelectedId);
  if (!client) {
    el('p', '从左边选择一个 AI，调整它能读到的内容。', box).className = 'hint';
    return;
  }
  if (client.revoked) {
    el('p', '这个连接已被撤销，无法调整权限。', box).className = 'hint';
    return;
  }
  el('h2', client.name, box);
  if (client.policy.legacy_fallback) {
    // 默认拒绝之后，缺策略行的旧连接在后端即不可读：这里必须与后端一致，
    // 不能说「全部可读」。
    const note = el('p', '旧连接没有单独设置过权限，当前默认拒绝读取。在下方勾选类别并保存后即成为显式授权；如需恢复写入，请重新连接或联系所有者。', box);
    note.className = 'callout warn';
  } else if (!client.policy.categories.length) {
    const none = el('p', '目前没有授权它读取任何类别，所以它读到的内容是空的。勾选下面的类别并保存后才会生效。', box);
    none.className = 'callout warn';
  }
  // 授权结果以后端策略为准；这里只如实呈现，不代表它已经读取过。
  el('p', `当前授权结果：可读 ${client.policy.categories.length} 类 · `
    + (client.policy.can_write ? '可提出补充（仍需你确认）' : '只读，不能写入')
    + ` · 已授权的资料来源 ${(client.sources || []).length} 个`, box).className = 'hint';

  el('h3', '按类别', box);
  const cats = el('div', undefined, box); cats.className = 'chips';
  const selected = new Set(client.policy.categories);
  for (const key of accessData.categories) {
    const label = el('label', undefined, cats); label.className = 'chip';
    const input = el('input', undefined, label); input.type = 'checkbox';
    input.value = key;
    input.checked = selected.has(key);
    label.append(document.createTextNode(' ' + (CATEGORY_LABELS[key] || key)));
  }
  const write = el('label', '允许它补充认识（写入仍需逐条审核）', box);
  const writeInput = el('input', undefined, write); writeInput.type = 'checkbox';
  writeInput.checked = client.policy.can_write;

  const save = el('button', '保存这个 AI 的权限', box); save.className = 'primary';
  save.onclick = () => run(async () => {
    const categories = [...cats.querySelectorAll('input:checked')].map(i => i.value);
    await act('client-policy-update', { client: client.id, can_write: writeInput.checked, categories });
    tell('权限已保存并写入审计记录。', 'ok');
    await loadAccess();
    renderAccessClients();
    renderAccessDetail();
  });

  el('h3', '按单条记忆', box);
  el('p', '单条禁止优先于类别允许，由后端强制执行。', box).className = 'hint';
  const denied = new Set(client.denied_items || []);
  const items = (library.items || []).filter(e => e.status === 'active');
  for (const entry of items.slice(0, 200)) {
    const row = el('label', undefined, box); row.className = 'access-row';
    const input = el('input', undefined, row); input.type = 'checkbox';
    input.checked = !denied.has(entry.id);
    input.onchange = () => run(async () => {
      if (input.checked) await act('entry-allow', { client: client.id, id: entry.id });
      else await act('entry-deny', { client: client.id, id: entry.id });
      tell(input.checked ? `已允许读取「${entry.title}」。` : `已禁止读取「${entry.title}」。`, 'ok');
      await loadAccess();
      renderAccessDetail();
    });
    el('span', entry.title + (entry.is_fact ? '（事实）' : '（笔记）'), row);
  }
  if (!items.length) el('p', '还没有任何记忆条目。', box).className = 'hint';

  el('h3', '以这个 AI 的视角看', box);
  const previewBox = el('details', undefined, box);
  el('summary', '显示它实际能读到的内容（后端权限引擎计算）', previewBox);
  const previewList = el('ol', undefined, previewBox);
  const loadPreview = async () => {
    const result = await act('access-preview', { client: client.id });
    clear(previewList);
    for (const item of result.items || [])
      el('li', `${item.content || '（无正文）'}` + (item.fact_key ? ` — ${CATEGORY_LABELS[item.fact_key] || item.fact_key}` : ''), previewList);
    if (!(result.items || []).length) el('li', '（它现在什么都读不到）', previewList);
  };
  previewBox.addEventListener('toggle', () => {
    if (previewBox.open) run(loadPreview);
  });

  const revoke = el('button', '撤销这个连接', box); revoke.className = 'danger';
  revoke.onclick = () => run(async () => {
    const yes = await confirmAction({
      title: '撤销这个 AI 的连接？',
      body: '撤销后它会立即无法读取；已经交给它的资料无法收回。',
      confirm: '撤销连接', danger: true,
    });
    if (!yes) return;
    await act('revoke', { id: client.id });
    tell('连接已撤销。', 'ok');
    await refresh();
    renderAccess();
  });
}

/* ── 人生档案：视图切换与复盘 ─────────────────────────────────────── */

$('lib-view').onchange = () => updateView(renderLibrary);

$('reflect-save').onclick = () => run(async () => {
  const title = $('reflect-title').value.trim();
  const content = $('reflect-content').value.trim();
  if (!content) throw new Error('请写下复盘内容。');
  await act('context-create', {
    title: title || '未命名复盘',
    content,
    category: '复盘记录',
    evidence: '用户在人生档案中手动写入的复盘',
  });
  $('reflect-title').value = '';
  $('reflect-content').value = '';
  $('reflect-result').textContent = '复盘记录已保存（本地笔记，不会自动给 AI）。可在分类筛选里查看。';
  tell('复盘记录已保存。', 'ok');
  await refresh();
});

/* ── The Living Archive shell：主题切换与 Red Pill 入口 ───────────── */
(function initShellExtras() {
  const themeKey = 'pac-theme';
  const applyTheme = (theme) => { document.body.dataset.theme = theme; };
  try {
    const saved = localStorage.getItem(themeKey);
    if (saved === 'dark' || saved === 'light') applyTheme(saved);
  } catch (e) { /* 存储不可用时保持浅色默认 */ }
  $('theme-toggle').addEventListener('click', () => {
    const next = document.body.dataset.theme === 'dark' ? 'light' : 'dark';
    applyTheme(next);
    try { localStorage.setItem(themeKey, next); } catch (e) { /* 忽略 */ }
    tell(next === 'dark' ? '已切换深色主题' : '已切换浅色主题', 'ok');
  });
  $('rail-redpill').addEventListener('click', () => page('settings'));
})();
