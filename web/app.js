/* 青禾优选 · 客服知识库平台 前端（Vue 3 + Element Plus，单文件，无构建步骤） */
const { createApp, reactive, ref, computed, onMounted, onBeforeUnmount, watch, nextTick, h } = Vue;
const { ElMessage, ElMessageBox } = ElementPlus;

/* ------------------------------------------------------------------ 接口封装 */
const store = reactive({ token: localStorage.getItem('kb_token') || '', user: null, system: null, page: 'chat' });

async function request(method, url, body, isForm) {
  const headers = {};
  if (store.token) headers.Authorization = 'Bearer ' + store.token;
  if (body && !isForm) headers['Content-Type'] = 'application/json';
  const res = await fetch(url, { method, headers, body: body ? (isForm ? body : JSON.stringify(body)) : undefined });
  if (res.status === 401) { logout(); throw new Error('登录已过期，请重新登录'); }
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(data.detail || `请求失败（${res.status}）`);
  return data;
}
const api = {
  get: (u) => request('GET', u), post: (u, b) => request('POST', u, b), put: (u, b) => request('PUT', u, b),
  del: (u) => request('DELETE', u), form: (u, fd) => request('POST', u, fd, true),
};
function can(p) { return !!store.user && store.user.perms.includes(p); }
function logout() { store.token = ''; store.user = null; localStorage.removeItem('kb_token'); }
function toast(e) { ElMessage.error(e.message || String(e)); }
const OUTCOME = { answered: ['已回答', 'success'], faq: ['FAQ 缓存', 'primary'], denied: ['权限拦截', 'danger'], gap: ['知识缺口', 'warning'] };

/* 回答渲染：屏蔽原始 HTML，把 [n] 变成可点的引用角标 */
marked.use({ renderer: { html() { return ''; } }, breaks: true });
function renderAnswer(text) {
  const html = marked.parse(text || '');
  return html.replace(/\[(\d{1,2})\]/g, '<sup class="cite-mark" data-n="$1">$1</sup>');
}

/* ------------------------------------------------------------------ 公共组件：四维权限编辑器 */
const AclEditor = {
  props: ['modelValue', 'org'],
  emits: ['update:modelValue'],
  setup(props, { emit }) {
    const state = reactive({ global: false, depts: [], roles: [], users: [] });
    const load = (acl) => {
      state.global = acl.some(a => a.kind === 'global');
      state.depts = acl.filter(a => a.kind === 'department').map(a => a.ref_id);
      state.roles = acl.filter(a => a.kind === 'role').map(a => a.ref_id);
      state.users = acl.filter(a => a.kind === 'user').map(a => a.ref_id);
    };
    load(props.modelValue || []);
    watch(() => props.modelValue, v => {
      const cur = JSON.stringify(build());
      if (JSON.stringify(v || []) !== cur) load(v || []);
    });
    function build() {
      const acl = [];
      if (state.global) acl.push({ kind: 'global' });
      state.depts.forEach(id => acl.push({ kind: 'department', ref_id: id }));
      state.roles.forEach(id => acl.push({ kind: 'role', ref_id: id }));
      state.users.forEach(id => acl.push({ kind: 'user', ref_id: id }));
      return acl;
    }
    watch(state, () => emit('update:modelValue', build()), { deep: true });
    const deptTree = computed(() => {
      const map = (n) => ({ value: n.id, label: n.name, children: (n.children || []).map(map) });
      return (props.org.depts || []).map(map);
    });
    return { state, deptTree };
  },
  template: `
  <div class="acl-editor">
    <div class="acl-row"><span class="acl-k">全局</span><el-switch v-model="state.global" active-text="所有登录用户可读" /></div>
    <div class="acl-row"><span class="acl-k">部门</span>
      <el-tree-select v-model="state.depts" :data="deptTree" multiple check-strictly :render-after-expand="false" show-checkbox
        placeholder="选择部门（含下级部门）" style="width:100%" :disabled="state.global" clearable /></div>
    <div class="acl-row"><span class="acl-k">角色</span>
      <el-select v-model="state.roles" multiple placeholder="选择角色" style="width:100%" :disabled="state.global" clearable>
        <el-option v-for="r in org.roles" :key="r.id" :label="r.name" :value="r.id" /></el-select></div>
    <div class="acl-row"><span class="acl-k">个人</span>
      <el-select v-model="state.users" multiple filterable placeholder="选择人员" style="width:100%" :disabled="state.global" clearable>
        <el-option v-for="u in org.users" :key="u.id" :label="u.name + '（' + (u.dept_name||'') + '）'" :value="u.id" /></el-select></div>
    <div class="acl-tip">四个维度满足任意一个即可读取；都不选则任何人不可读（管理员仍可在后台看到）。</div>
  </div>`
};

async function loadOrg() {
  const [d, r, u] = await Promise.all([api.get('/api/depts'), api.get('/api/roles'), api.get('/api/users')]);
  return { depts: d.tree, flatDepts: d.flat, roles: r, users: u };
}

/* ------------------------------------------------------------------ 登录 */
const LoginView = {
  setup() {
    const form = reactive({ username: 'zhangmin', password: '123456' });
    const loading = ref(false);
    const demo = [
      ['zhangmin', '张敏', '客服部·售后一组 客服专员 / 普通员工'], ['zhouqiming', '周启明', '总经办 运营副总经理 / 管理层'],
      ['hewanqing', '何婉清', '人力资源部经理 / 部门经理'], ['lixiaowen', '李晓雯', '客服组长 / 个人权限演示'],
      ['wangfang', '王芳', '商家管理部 专员 / 普通员工'], ['zhaolei', '赵磊', '客服部 / 知识管理员'], ['zhengkai', '郑凯', '技术部经理 / 系统管理员'],
    ];
    async function submit() {
      loading.value = true;
      try {
        const r = await api.post('/api/login', form);
        store.token = r.token; store.user = r.user; localStorage.setItem('kb_token', r.token);
        store.system = await api.get('/api/system');
        store.page = can('chat:use') ? 'chat' : 'docs';
      } catch (e) { toast(e); } finally { loading.value = false; }
    }
    return { form, loading, submit, demo };
  },
  template: `
  <div class="login-wrap">
    <div class="login-card">
      <div class="login-brand"><div class="logo">禾</div><div><div class="t1">青禾优选 · 客服知识库</div><div class="t2">售后政策 · 平台规则 · 商品知识 · 内部制度，按权限问答，带出处</div></div></div>
      <el-form @submit.prevent="submit" label-position="top">
        <el-form-item label="用户名"><el-input v-model="form.username" size="large" /></el-form-item>
        <el-form-item label="密码"><el-input v-model="form.password" type="password" size="large" show-password @keyup.enter="submit" /></el-form-item>
        <el-button type="primary" size="large" style="width:100%" :loading="loading" @click="submit">登录</el-button>
      </el-form>
      <div class="demo-title">演示账号（密码均为 123456）</div>
      <div class="demo-list">
        <div v-for="d in demo" :key="d[0]" class="demo-item" :class="{on: form.username===d[0]}" @click="form.username=d[0]">
          <b>{{d[1]}}</b><span>{{d[2]}}</span></div>
      </div>
    </div>
  </div>`
};

/* ------------------------------------------------------------------ 智能问答 */
const ChatView = {
  setup() {
    const sessions = ref([]);
    const sid = ref(null);
    const msgs = ref([]);
    const input = ref('');
    const busy = ref(false);
    const box = ref(null);
    const active = ref(null); // 右侧引用详情
    const suggestions = [
      '出差去杭州，酒店最多能报多少？', '高管的股权激励怎么归属？', '自营普通商品满多少包邮？', 'PLUS 会员买生鲜坏了 80 元，能极速退款吗？',
      '笔记本电脑保修多久？', '空调铜管一共用了 5 米，要额外付多少？', '双 11 买的冰箱降价了还能价保吗？', '收到的水果坏了怎么退款？', '海外直邮的奶粉清关卡住了怎么办？',
    ];
    async function loadSessions() { sessions.value = await api.get('/api/sessions'); }
    async function open(s) {
      sid.value = s.id; active.value = null;
      const rows = await api.get(`/api/sessions/${s.id}/messages`);
      msgs.value = rows.map(r => ({ role: r.role, text: r.content, citations: r.meta?.citations || [], outcome: r.meta?.outcome, log_id: r.meta?.log_id,
        notices: r.meta?.notice ? [{ level: 'partial', text: r.meta.notice }] : [], stats: null, cache: r.meta?.cache_hit }));
      scroll();
    }
    function newChat() { sid.value = null; msgs.value = []; active.value = null; }
    async function remove(s) { await api.del(`/api/sessions/${s.id}`); if (sid.value === s.id) newChat(); loadSessions(); }
    function scroll() { nextTick(() => { if (box.value) box.value.scrollTop = box.value.scrollHeight; }); }
    async function send(q) {
      const question = (q || input.value).trim();
      if (!question || busy.value) return;
      input.value = ''; busy.value = true;
      msgs.value.push({ role: 'user', text: question });
      const m = reactive({ role: 'assistant', text: '', citations: [], notices: [], outcome: null, stats: null, rewritten: '', streaming: true, source: 'rag' });
      msgs.value.push(m); scroll();
      try {
        const res = await fetch('/api/chat/stream', { method: 'POST', headers: { 'Content-Type': 'application/json', Authorization: 'Bearer ' + store.token },
          body: JSON.stringify({ question, session_id: sid.value }) });
        if (res.status === 401) { logout(); return; }
        if (!res.ok) { const d = await res.json().catch(() => ({})); throw new Error(d.detail || res.status); }
        const reader = res.body.getReader(); const dec = new TextDecoder(); let buf = '';
        while (true) {
          const { value, done } = await reader.read();
          if (done) break;
          buf += dec.decode(value, { stream: true });
          let i;
          while ((i = buf.indexOf('\n\n')) >= 0) {
            const line = buf.slice(0, i).trim(); buf = buf.slice(i + 2);
            if (!line.startsWith('data:')) continue;
            const ev = JSON.parse(line.slice(5));
            if (ev.event === 'meta') { if (!sid.value) { sid.value = ev.session_id; loadSessions(); } m.rewritten = ev.rewritten; }
            else if (ev.event === 'expand') { m.expand = ev; }
            else if (ev.event === 'delta') { m.text += ev.text; scroll(); }
            else if (ev.event === 'citations') { m.citations = ev.items; m.source = ev.source; m.faqQuestion = ev.faq_question; }
            else if (ev.event === 'notice') m.notices.push(ev);
            else if (ev.event === 'done') { m.outcome = ev.outcome; m.stats = ev; m.log_id = ev.log_id; }
            else if (ev.event === 'error') throw new Error(ev.text);
          }
        }
      } catch (e) { m.text += `\n\n（出错了：${e.message}）`; }
      finally { m.streaming = false; busy.value = false; scroll(); }
    }
    function clickAnswer(e, m) {
      const t = e.target.closest('.cite-mark');
      if (!t) return;
      const c = m.citations.find(c => String(c.n) === t.dataset.n);
      if (c) active.value = c;
    }
    async function feedback(m, v) { await api.post('/api/feedback', { log_id: m.log_id, value: v }); m.fb = v; ElMessage.success('感谢反馈'); }
    onMounted(loadSessions);
    return { sessions, sid, msgs, input, busy, box, send, open, newChat, remove, suggestions, renderAnswer, clickAnswer, active, feedback, OUTCOME, store };
  },
  template: `
  <div class="chat-page">
    <aside class="chat-side">
      <el-button type="primary" plain style="width:100%" @click="newChat"><el-icon><Plus/></el-icon>&nbsp;新对话</el-button>
      <div class="side-title">历史会话</div>
      <div class="sess-list">
        <div v-for="s in sessions" :key="s.id" class="sess" :class="{on: s.id===sid}" @click="open(s)">
          <span class="sess-t">{{s.title}}</span>
          <el-icon class="sess-x" @click.stop="remove(s)"><Close/></el-icon>
        </div>
        <div v-if="!sessions.length" class="muted small" style="padding:8px">还没有会话</div>
      </div>
    </aside>
    <section class="chat-main">
      <div class="chat-box" ref="box">
        <div v-if="!msgs.length" class="chat-empty">
          <div class="hello">你好，{{store.user.name}}</div>
          <div class="muted">问售后政策、平台规则、商品知识或公司制度。回答只基于你有权访问的知识，并标注出处。</div>
          <div class="sugg"><span v-for="q in suggestions" :key="q" class="chip" @click="send(q)">{{q}}</span></div>
        </div>
        <template v-for="(m, i) in msgs" :key="i">
          <div v-if="m.role==='user'" class="msg user"><div class="bubble">{{m.text}}</div></div>
          <div v-else class="msg bot">
            <div class="avatar">禾</div>
            <div class="bot-body">
              <div v-if="m.rewritten" class="rewrite"><el-icon><Search/></el-icon> 检索用的完整问题：{{m.rewritten}}</div>
              <div v-if="m.expand" class="rewrite"><el-icon><Refresh/></el-icon> 相似度偏低（{{m.expand.before}}），改写为「{{m.expand.query}}」二次检索：{{m.expand.after}}{{m.expand.after > m.expand.before ? '，采用' : '，未采用'}}</div>
              <div class="answer" :class="{streaming: m.streaming}" v-html="renderAnswer(m.text)" @click="clickAnswer($event, m)"></div>
              <div v-for="(n, k) in m.notices" :key="k" class="notice" :class="'n-'+n.level">
                <el-icon v-if="n.level==='denied'"><Lock/></el-icon><el-icon v-else-if="n.level==='gap'"><Warning/></el-icon><el-icon v-else><InfoFilled/></el-icon>
                <span>{{n.text}}</span></div>
              <div v-if="m.source==='faq' && m.outcome" class="notice n-faq"><el-icon><Lightning/></el-icon><span>命中已发布 FAQ「{{m.faqQuestion}}」，直接返回审核过的答案，未调用大模型。</span></div>
              <div v-if="m.citations.length" class="cites">
                <div v-for="c in m.citations" :key="c.n" class="cite-card" :class="{on: active===c}" @click="active=c">
                  <span class="cn">{{c.n}}</span>
                  <div class="cbody"><div class="ct">{{c.title}} <el-tag v-if="c.status==='已废止'" size="small" type="danger">已废止</el-tag></div>
                    <div class="cs">{{c.section || '正文'}}<span v-if="c.page"> · 第 {{c.page}} 页</span></div></div>
                </div>
              </div>
              <div v-if="m.stats" class="stats">
                <el-tag size="small" :type="OUTCOME[m.outcome]?.[1]" effect="plain">{{OUTCOME[m.outcome]?.[0]}}</el-tag>
                <span>首字 {{m.stats.ttft_ms}} ms</span><span>总耗时 {{m.stats.latency_ms}} ms</span>
                <span>Token {{m.stats.prompt_tokens}} + {{m.stats.completion_tokens}}</span><span>最高相似度 {{m.stats.top_score}}</span>
                <span class="fb" v-if="m.log_id"><el-icon :class="{on:m.fb===1}" @click="feedback(m,1)"><CircleCheck/></el-icon><el-icon :class="{on:m.fb===-1}" @click="feedback(m,-1)"><CircleClose/></el-icon></span>
              </div>
            </div>
          </div>
        </template>
      </div>
      <div class="chat-input">
        <el-input v-model="input" type="textarea" :autosize="{minRows:2,maxRows:5}" resize="none" placeholder="输入问题，Enter 发送，Shift+Enter 换行"
          @keydown.enter.exact.prevent="send()" :disabled="busy" />
        <el-button type="primary" :loading="busy" @click="send()" class="send-btn">发送</el-button>
      </div>
    </section>
    <aside class="cite-panel" v-if="active">
      <div class="cp-head"><b>引用原文 [{{active.n}}]</b><el-icon class="pointer" @click="active=null"><Close/></el-icon></div>
      <div class="cp-title">{{active.title}}</div>
      <div class="cp-meta"><span v-if="active.version">版本 {{active.version}}</span><span>{{active.status}}</span><span>相似度 {{active.score}}</span></div>
      <div class="cp-sec">{{active.section}}</div>
      <div class="cp-text" v-html="renderAnswer(active.text)"></div>
    </aside>
  </div>`
};

/* ------------------------------------------------------------------ 知识管理 */
const DocsView = {
  components: { AclEditor },
  setup() {
    const list = ref([]); const cats = ref([]); const manage = ref(false);
    const filter = reactive({ keyword: '', category: '', status: '' });
    const loading = ref(false);
    const org = ref({ depts: [], roles: [], users: [] });
    const selected = ref([]);
    async function load() {
      loading.value = true;
      try {
        const qs = new URLSearchParams(filter).toString();
        const r = await api.get('/api/docs?' + qs); list.value = r.items; cats.value = r.categories; manage.value = r.manage;
      } catch (e) { toast(e); } finally { loading.value = false; }
    }
    // 上传
    const up = reactive({ show: false, mode: 'batch', files: [], category: '', acl: [{ kind: 'global' }], job: null, progress: 0, items: [], busy: false });
    function openUpload() { Object.assign(up, { show: true, files: [], job: null, progress: 0, items: [], busy: false, acl: [{ kind: 'global' }] }); }
    function onFiles(file, files) { up.files = files; }
    async function doUpload() {
      if (!up.files.length) return ElMessage.warning('请先选择文件');
      up.busy = true;
      const fd = new FormData();
      fd.append('category', up.category); fd.append('acl', JSON.stringify(up.acl));
      try {
        if (up.files.length === 1 && up.mode === 'single') {
          fd.append('file', up.files[0].raw);
          const d = await api.form('/api/docs/upload', fd);
          ElMessage.success(`导入完成：${d.title}，${d.chunk_count} 个切片`); up.show = false; load();
        } else {
          up.files.forEach(f => fd.append('files', f.raw));
          const r = await api.form('/api/docs/batch', fd);
          up.job = r.job_id; poll();
        }
      } catch (e) { toast(e); up.busy = false; }
    }
    async function poll() {
      const j = await api.get('/api/jobs/' + up.job);
      up.items = j.items; up.progress = Math.round(100 * (j.done + j.failed) / j.total);
      if (j.status !== 'finished') setTimeout(poll, 600);
      else { up.busy = false; ElMessage.success(`批量导入结束：成功 ${j.done}，失败 ${j.failed}`); load(); }
    }
    // 详情
    const dr = reactive({ show: false, doc: null, chunks: [], acl: [], edit: null, newText: '', newSection: '', tab: 'chunks' });
    async function openDoc(d) {
      try { const r = await api.get('/api/docs/' + d.id); Object.assign(dr, { show: true, doc: r.doc, chunks: r.chunks, acl: r.acl, edit: null, tab: 'chunks' }); }
      catch (e) { toast(e); }
    }
    async function saveMeta() {
      const d = dr.doc;
      try { await api.put('/api/docs/' + d.id, { title: d.title, category: d.category, status: d.status, version: d.version, effective_date: d.effective_date, owner_dept: d.owner_dept, enabled: d.enabled });
        ElMessage.success('已保存'); load(); } catch (e) { toast(e); }
    }
    async function saveChunk(c) {
      try { const r = await api.put('/api/chunks/' + c.id, { text: c._text }); Object.assign(c, r); c._editing = false; ElMessage.success('切片已更新并重新向量化'); } catch (e) { toast(e); }
    }
    async function toggleChunk(c) { try { await api.put('/api/chunks/' + c.id, { enabled: !c.enabled }); c.enabled = c.enabled ? 0 : 1; } catch (e) { toast(e); } }
    async function delChunk(c) {
      await ElMessageBox.confirm('删除这个切片？', '确认', { type: 'warning' });
      await api.del('/api/chunks/' + c.id); dr.chunks = dr.chunks.filter(x => x.id !== c.id); load();
    }
    async function addChunk() {
      if (!dr.newText.trim()) return;
      try { const c = await api.post(`/api/docs/${dr.doc.id}/chunks`, { text: dr.newText, section: dr.newSection }); dr.chunks.push(c); dr.newText = ''; ElMessage.success('已新增'); load(); }
      catch (e) { toast(e); }
    }
    async function reparse(d) {
      try { await api.post(`/api/docs/${d.id}/reparse`); ElMessage.success('已重新解析'); load(); } catch (e) { toast(e); }
    }
    async function delDoc(d) {
      await ElMessageBox.confirm(`删除《${d.title}》及其全部切片？`, '确认删除', { type: 'warning' });
      try { await api.del('/api/docs/' + d.id); ElMessage.success('已删除'); load(); } catch (e) { toast(e); }
    }
    // 权限
    const ac = reactive({ show: false, docs: [], acl: [] });
    async function openAcl(docs) {
      if (!org.value.roles.length) org.value = await loadOrg();
      let acl = [{ kind: 'global' }];
      if (docs.length === 1) acl = (await api.get('/api/docs/' + docs[0].id)).acl;
      Object.assign(ac, { show: true, docs, acl });
    }
    async function saveAcl() {
      try {
        if (ac.docs.length === 1) await api.put(`/api/docs/${ac.docs[0].id}/acl`, { acl: ac.acl });
        else await api.post('/api/docs/acl/batch', { doc_ids: ac.docs.map(d => d.id), acl: ac.acl });
        ElMessage.success('权限已更新，立即生效'); ac.show = false; load();
      } catch (e) { toast(e); }
    }
    onMounted(load);
    return { list, cats, filter, load, loading, manage, can, up, openUpload, onFiles, doUpload, dr, openDoc, saveMeta, saveChunk, toggleChunk, delChunk, addChunk,
      reparse, delDoc, ac, openAcl, saveAcl, org, selected, renderAnswer };
  },
  template: `
  <div class="page">
    <div class="page-head"><div><h2>知识管理</h2><div class="muted">一篇文档即一个知识单元，权限配置在文档上；切片可单独编辑、停用。</div></div>
      <div><el-button v-if="can('kb:acl')" :disabled="!selected.length" @click="openAcl(selected)">批量设置权限（{{selected.length}}）</el-button>
        <el-button v-if="can('kb:import')" type="primary" @click="openUpload"><el-icon><Upload/></el-icon>&nbsp;导入文档</el-button></div></div>
    <div class="toolbar">
      <el-input v-model="filter.keyword" placeholder="标题或文件编号" clearable style="width:220px" @change="load" />
      <el-select v-model="filter.category" placeholder="全部分类" clearable style="width:150px" @change="load"><el-option v-for="c in cats" :key="c" :label="c" :value="c" /></el-select>
      <el-select v-model="filter.status" placeholder="全部状态" clearable style="width:130px" @change="load">
        <el-option label="有效" value="有效" /><el-option label="已废止" value="已废止" /><el-option label="解析失败" value="failed" /></el-select>
      <span class="muted small">共 {{list.length}} 篇 · {{list.reduce((s,d)=>s+(d.chunk_count||0),0)}} 个切片</span>
    </div>
    <el-table :data="list" v-loading="loading" stripe @selection-change="v=>selected=v" height="calc(100vh - 230px)">
      <el-table-column v-if="can('kb:acl')" type="selection" width="40" />
      <el-table-column label="标题" min-width="250"><template #default="{row}">
        <a class="link" @click="openDoc(row)">{{row.title}}</a>
        <div class="muted small">{{row.doc_no || row.filename}}</div></template></el-table-column>
      <el-table-column prop="category" label="分类" width="100" />
      <el-table-column label="格式" width="70"><template #default="{row}"><span class="fmt">{{row.fmt.toUpperCase()}}</span></template></el-table-column>
      <el-table-column label="版本 / 生效" width="140"><template #default="{row}">{{row.version||'—'}}<div class="muted small">{{row.effective_date||''}}</div></template></el-table-column>
      <el-table-column label="状态" width="90"><template #default="{row}">
        <el-tag v-if="row.import_status==='failed'" type="danger" size="small">解析失败</el-tag>
        <el-tag v-else-if="row.import_status!=='done'" type="info" size="small">{{row.import_status}}</el-tag>
        <el-tag v-else :type="row.status==='已废止'?'danger':'success'" size="small" effect="plain">{{row.status}}</el-tag>
        <el-tag v-if="!row.enabled" type="info" size="small">停用</el-tag></template></el-table-column>
      <el-table-column prop="chunk_count" label="切片" width="64" align="right" />
      <el-table-column label="数据权限" min-width="200"><template #default="{row}">
        <span v-for="l in row.acl_labels" :key="l" class="acl-chip" :class="{g: l==='全局公开'}">{{l}}</span></template></el-table-column>
      <el-table-column label="操作" width="230" fixed="right"><template #default="{row}">
        <el-button link type="primary" @click="openDoc(row)">查看</el-button>
        <el-button v-if="can('kb:acl')" link type="primary" @click="openAcl([row])">权限</el-button>
        <el-button v-if="can('kb:edit')" link type="primary" @click="reparse(row)">重新解析</el-button>
        <el-button v-if="can('kb:delete')" link type="danger" @click="delDoc(row)">删除</el-button>
      </template></el-table-column>
    </el-table>

    <el-dialog v-model="up.show" title="导入文档" width="640px" :close-on-click-modal="false">
      <el-radio-group v-model="up.mode" style="margin-bottom:12px"><el-radio-button value="single" label="single">单篇导入</el-radio-button><el-radio-button value="batch" label="batch">批量导入</el-radio-button></el-radio-group>
      <el-upload drag :auto-upload="false" :multiple="up.mode==='batch'" :limit="up.mode==='single'?1:100" :on-change="onFiles" :on-remove="(f,fs)=>up.files=fs" accept=".pdf,.docx,.md,.txt" :disabled="up.busy">
        <el-icon class="el-icon--upload"><UploadFilled/></el-icon>
        <div class="el-upload__text">拖入文件，或<em>点击选择</em></div>
        <template #tip><div class="muted small">支持 PDF、Word（.docx）、Markdown、TXT。解析时保留标题层级，表格单独成块，跨页表格自动合并。</div></template>
      </el-upload>
      <el-form label-width="80px" style="margin-top:14px">
        <el-form-item label="分类"><el-input v-model="up.category" placeholder="不填则按所在文件夹推断" /></el-form-item>
        <el-form-item label="数据权限"><AclEditor v-if="can('kb:acl') && org.roles.length" v-model="up.acl" :org="org" /><span v-else class="muted small">默认全局公开；没有权限配置功能的账号导入后，请联系知识管理员调整权限。</span></el-form-item>
      </el-form>
      <div v-if="up.job" class="job">
        <el-progress :percentage="up.progress" :stroke-width="14" />
        <div class="job-items"><div v-for="it in up.items" :key="it.filename" class="job-it">
          <span>{{it.filename}}</span>
          <el-tag size="small" :type="it.status==='done'?'success':it.status==='failed'?'danger':'info'">{{ {waiting:'等待',parsing:'解析中',done:'完成 · '+(it.chunks||0)+' 切片',failed:'失败'}[it.status] }}</el-tag>
          <span v-if="it.error" class="err small">{{it.error}}</span></div></div>
      </div>
      <template #footer><el-button @click="up.show=false">关闭</el-button><el-button type="primary" :loading="up.busy" @click="doUpload">开始导入</el-button></template>
    </el-dialog>

    <el-dialog v-model="ac.show" :title="ac.docs.length===1 ? '数据权限：' + ac.docs[0].title : '批量设置数据权限（' + ac.docs.length + ' 篇）'" width="600px">
      <AclEditor v-model="ac.acl" :org="org" />
      <template #footer><el-button @click="ac.show=false">取消</el-button><el-button type="primary" @click="saveAcl">保存</el-button></template>
    </el-dialog>

    <el-drawer v-model="dr.show" :title="dr.doc?.title" size="60%">
      <template v-if="dr.doc">
        <el-tabs v-model="dr.tab">
          <el-tab-pane label="切片" name="chunks">
            <div class="muted small" style="margin-bottom:8px">共 {{dr.chunks.length}} 个切片。编辑后自动重新向量化；停用的切片不参与检索。</div>
            <div v-for="c in dr.chunks" :key="c.id" class="chunk" :class="{off: !c.enabled}">
              <div class="chunk-h"><span class="seq">#{{c.seq}}</span><span class="sec">{{c.section || '（无章节）'}}</span>
                <el-tag size="small" v-if="c.kind==='table'" type="warning" effect="plain">表格</el-tag><span v-if="c.page" class="muted small">第 {{c.page}} 页</span>
                <span class="sp"></span>
                <template v-if="can('kb:edit')">
                  <el-button link size="small" @click="c._editing=!c._editing; c._text=c.text">{{c._editing?'取消':'编辑'}}</el-button>
                  <el-button link size="small" @click="toggleChunk(c)">{{c.enabled?'停用':'启用'}}</el-button>
                  <el-button link size="small" type="danger" @click="delChunk(c)">删除</el-button></template></div>
              <el-input v-if="c._editing" v-model="c._text" type="textarea" :autosize="{minRows:3,maxRows:14}" />
              <div v-if="c._editing" style="text-align:right;margin-top:6px"><el-button size="small" type="primary" @click="saveChunk(c)">保存</el-button></div>
              <div v-else class="chunk-t" v-html="renderAnswer(c.text)"></div>
            </div>
            <div v-if="can('kb:edit')" class="chunk add"><div class="chunk-h"><b>新增切片</b></div>
              <el-input v-model="dr.newSection" placeholder="章节（可选）" style="margin-bottom:6px" />
              <el-input v-model="dr.newText" type="textarea" :autosize="{minRows:3}" placeholder="切片内容" />
              <div style="text-align:right;margin-top:6px"><el-button size="small" type="primary" @click="addChunk">新增</el-button></div></div>
          </el-tab-pane>
          <el-tab-pane label="基本信息" name="meta">
            <el-form label-width="90px" style="max-width:520px">
              <el-form-item label="标题"><el-input v-model="dr.doc.title" :disabled="!can('kb:edit')" /></el-form-item>
              <el-form-item label="分类"><el-input v-model="dr.doc.category" :disabled="!can('kb:edit')" /></el-form-item>
              <el-form-item label="文件编号"><el-input v-model="dr.doc.doc_no" disabled /></el-form-item>
              <el-form-item label="版本"><el-input v-model="dr.doc.version" :disabled="!can('kb:edit')" /></el-form-item>
              <el-form-item label="生效日期"><el-input v-model="dr.doc.effective_date" :disabled="!can('kb:edit')" /></el-form-item>
              <el-form-item label="归口部门"><el-input v-model="dr.doc.owner_dept" :disabled="!can('kb:edit')" /></el-form-item>
              <el-form-item label="状态"><el-radio-group v-model="dr.doc.status" :disabled="!can('kb:edit')"><el-radio value="有效" label="有效">有效</el-radio><el-radio value="已废止" label="已废止">已废止</el-radio></el-radio-group></el-form-item>
              <el-form-item label="启用"><el-switch v-model="dr.doc.enabled" :active-value="1" :inactive-value="0" :disabled="!can('kb:edit')" /></el-form-item>
              <el-form-item label="数据权限"><span v-for="l in dr.doc.acl_labels" :key="l" class="acl-chip">{{l}}</span></el-form-item>
              <el-form-item label="原文件"><a class="link" :href="'/api/docs/'+dr.doc.id+'/file'" @click.prevent="download(dr.doc)">{{dr.doc.filename}}</a></el-form-item>
              <el-form-item v-if="can('kb:edit')"><el-button type="primary" @click="saveMeta">保存</el-button></el-form-item>
            </el-form>
          </el-tab-pane>
        </el-tabs>
      </template>
    </el-drawer>
  </div>`,
  methods: {
    async download(doc) {
      const res = await fetch('/api/docs/' + doc.id + '/file', { headers: { Authorization: 'Bearer ' + store.token } });
      if (!res.ok) return ElMessage.error('无法下载');
      const blob = await res.blob(); const a = document.createElement('a');
      a.href = URL.createObjectURL(blob); a.download = doc.filename; a.click();
    }
  },
  async mounted() { if (can('kb:acl')) this.org = await loadOrg(); }
};

/* ------------------------------------------------------------------ 权限模拟 + 检索测试 */
const AclSimView = {
  setup() {
    const org = ref({ users: [] }); const uid = ref(null); const data = ref(null);
    async function run() { if (uid.value) { try { data.value = await api.get('/api/acl/simulate?user_id=' + uid.value); } catch (e) { toast(e); } } }
    onMounted(async () => { org.value = await loadOrg(); uid.value = org.value.users.find(u => u.username === 'zhangmin')?.id; run(); });
    return { org, uid, data, run };
  },
  template: `
  <div class="page">
    <div class="page-head"><div><h2>权限模拟</h2><div class="muted">选一个人，看他能读哪些知识单元、靠哪个维度读到。问答时的过滤用的是同一套判定。</div></div></div>
    <div class="toolbar"><el-select v-model="uid" filterable style="width:320px" @change="run">
      <el-option v-for="u in org.users" :key="u.id" :value="u.id" :label="u.name + ' · ' + (u.dept_name||'') + ' · ' + u.roles.map(r=>r.name).join('、')" /></el-select>
      <span v-if="data" class="muted">可读 <b class="num">{{data.readable}}</b> / {{data.total}} 篇</span></div>
    <el-table v-if="data" :data="data.items" stripe height="calc(100vh - 220px)">
      <el-table-column prop="title" label="知识单元" min-width="260" />
      <el-table-column prop="category" label="分类" width="110" />
      <el-table-column label="配置的权限" min-width="220"><template #default="{row}"><span v-for="l in row.acl_labels" :key="l" class="acl-chip" :class="{g:l==='全局公开'}">{{l}}</span></template></el-table-column>
      <el-table-column label="结果" width="200"><template #default="{row}">
        <el-tag v-if="row.readable" type="success" size="small">可读 · 命中{{row.via.join('、')}}</el-tag><el-tag v-else type="danger" size="small" effect="plain">不可读</el-tag></template></el-table-column>
    </el-table>
  </div>`
};

const SearchTestView = {
  setup() {
    const q = ref('客服专员最多能直接补偿多少？'); const mode = ref('hybrid'); const asUser = ref(null); const org = ref({ users: [] });
    const res = ref(null); const busy = ref(false);
    async function run() {
      busy.value = true;
      try { res.value = await api.post('/api/search/test', { query: q.value, mode: mode.value, as_user: asUser.value || null }); } catch (e) { toast(e); } finally { busy.value = false; }
    }
    onMounted(async () => { org.value = await loadOrg(); });
    return { q, mode, asUser, org, res, busy, run, renderAnswer };
  },
  template: `
  <div class="page">
    <div class="page-head"><div><h2>检索测试</h2><div class="muted">看一个问题召回了哪些切片、关键词和向量两路的分数；可按某个用户的身份过滤，看权限拦掉了什么。</div></div></div>
    <div class="toolbar">
      <el-input v-model="q" style="width:380px" @keyup.enter="run" />
      <el-radio-group v-model="mode"><el-radio-button value="hybrid" label="hybrid">混合</el-radio-button><el-radio-button value="bm25" label="bm25">仅关键词</el-radio-button><el-radio-button value="vector" label="vector">仅向量</el-radio-button></el-radio-group>
      <el-select v-model="asUser" clearable placeholder="不过滤权限" style="width:200px"><el-option v-for="u in org.users" :key="u.id" :value="u.id" :label="'以 ' + u.name + ' 身份'" /></el-select>
      <el-button type="primary" :loading="busy" @click="run">检索</el-button>
    </div>
    <template v-if="res">
      <div class="muted small" style="margin:6px 0">最高向量相似度 <b>{{res.top_score.toFixed(3)}}</b>，拒答阈值 {{res.threshold}}。<span v-if="res.denied.length" class="err">被权限过滤 {{res.denied.length}} 条：{{res.denied.map(d=>d.title).join('、')}}</span></div>
      <div v-for="(c,i) in res.hits" :key="c.id" class="chunk">
        <div class="chunk-h"><span class="seq">{{i+1}}</span><b>{{c.title}}</b><span class="sec">{{c.section}}</span><el-tag v-if="c.status==='已废止'" size="small" type="danger">已废止</el-tag><span class="sp"></span>
          <span class="score">向量 {{c.vec_score.toFixed(3)}}</span><span class="score">BM25 {{c.bm25.toFixed(1)}}</span><span class="score">RRF {{c.rrf.toFixed(4)}}</span></div>
        <div class="chunk-t" v-html="renderAnswer(c.text)"></div>
      </div>
    </template>
  </div>`
};

/* ------------------------------------------------------------------ FAQ */
const FaqView = {
  setup() {
    const tab = ref('cand'); const cands = ref([]); const faqs = ref([]); const status = ref('pending');
    const mine = reactive({ days: 30, min_count: 5, busy: false, last: null });
    const edit = reactive({ show: false, id: null, question: '', answer: '' });
    async function loadC() { cands.value = (await api.get('/api/faq/candidates?status=' + status.value)).map(c => ({ ...c, _q: c.question, _a: c.answer })); }
    async function loadF() { faqs.value = await api.get('/api/faqs'); }
    async function doMine() {
      mine.busy = true;
      try { mine.last = await api.post('/api/faq/mine', { days: mine.days, min_count: mine.min_count });
        ElMessage.success(`分析 ${mine.last.logs} 条问答，${mine.last.clusters} 个高频簇，新增候选 ${mine.last.created}，更新 ${mine.last.updated}`); loadC(); }
      catch (e) { toast(e); } finally { mine.busy = false; }
    }
    async function publish(c) { try { await api.post(`/api/faq/candidates/${c.id}/publish`, { question: c._q, answer: c._a }); ElMessage.success('已发布，同类问题将直接命中缓存'); loadC(); loadF(); } catch (e) { toast(e); } }
    async function reject(c) { await api.post(`/api/faq/candidates/${c.id}/reject`); loadC(); }
    async function toggle(f) { await api.put('/api/faqs/' + f.id, { enabled: f.enabled ? 0 : 1 }); loadF(); }
    async function del(f) { await ElMessageBox.confirm('删除这条 FAQ？', '确认', { type: 'warning' }); await api.del('/api/faqs/' + f.id); loadF(); }
    function openEdit(f) { Object.assign(edit, { show: true, id: f ? f.id : null, question: f ? f.question : '', answer: f ? f.answer : '' }); }
    async function saveEdit() {
      try { if (edit.id) await api.put('/api/faqs/' + edit.id, { question: edit.question, answer: edit.answer }); else await api.post('/api/faqs', { question: edit.question, answer: edit.answer });
        edit.show = false; loadF(); } catch (e) { toast(e); }
    }
    onMounted(() => { loadC(); loadF(); });
    return { tab, cands, faqs, status, mine, doMine, publish, reject, toggle, del, edit, openEdit, saveEdit, loadC, renderAnswer };
  },
  template: `
  <div class="page">
    <div class="page-head"><div><h2>FAQ 沉淀</h2><div class="muted">从历史问答里把相似问题聚成簇，频次够高的推荐为候选 FAQ；审核发布后，同类问题直接返回审核过的答案，不再调用大模型。</div></div></div>
    <el-tabs v-model="tab">
      <el-tab-pane :label="'候选 FAQ'" name="cand">
        <div class="toolbar">
          <span>最近</span><el-input-number v-model="mine.days" :min="1" :max="90" size="small" /><span>天，出现</span><el-input-number v-model="mine.min_count" :min="2" :max="50" size="small" /><span>次以上</span>
          <el-button type="primary" :loading="mine.busy" @click="doMine"><el-icon><MagicStick/></el-icon>&nbsp;挖掘高频问题</el-button>
          <span class="sp"></span>
          <el-radio-group v-model="status" size="small" @change="loadC"><el-radio-button value="pending" label="pending">待审核</el-radio-button><el-radio-button value="published" label="published">已发布</el-radio-button><el-radio-button value="rejected" label="rejected">已驳回</el-radio-button></el-radio-group>
        </div>
        <div v-if="!cands.length" class="empty">暂无候选。先在“智能问答”里多问几次同类问题，或运行 scripts/demo_traffic.py 生成演示流量，再点“挖掘高频问题”。</div>
        <div v-for="c in cands" :key="c.id" class="faq-card">
          <div class="faq-top"><span class="cnt">{{c.count}}<small>次</small></span>
            <div style="flex:1"><el-input v-model="c._q" :disabled="c.status!=='pending'" /><div class="variants"><span v-for="v in c.variants" :key="v" class="vchip">{{v}}</span></div></div>
            <div class="conf">平均相似度<br><b>{{(c.confidence||0).toFixed(2)}}</b></div></div>
          <el-input v-model="c._a" type="textarea" :autosize="{minRows:3,maxRows:10}" :disabled="c.status!=='pending'" />
          <div class="faq-foot"><span class="muted small">出处：<span v-for="t in [...new Set(c.citations.map(x=>x.title))]" :key="t" class="acl-chip">{{t}}</span></span><span class="sp"></span>
            <template v-if="c.status==='pending'"><el-button size="small" @click="reject(c)">驳回</el-button><el-button size="small" type="primary" @click="publish(c)">审核通过并发布</el-button></template>
            <el-tag v-else size="small">{{c.status==='published'?'已发布':'已驳回'}} · {{c.reviewed_at}}</el-tag></div>
        </div>
      </el-tab-pane>
      <el-tab-pane label="已发布 FAQ" name="faq">
        <div class="toolbar"><el-button type="primary" plain @click="openEdit(null)">手动新增</el-button></div>
        <el-table :data="faqs" stripe>
          <el-table-column prop="question" label="问题" min-width="220" />
          <el-table-column label="答案" min-width="360"><template #default="{row}"><div class="faq-ans" v-html="renderAnswer(row.answer)"></div></template></el-table-column>
          <el-table-column prop="hits" label="命中次数" width="90" align="right" />
          <el-table-column label="状态" width="80"><template #default="{row}"><el-switch :model-value="!!row.enabled" @change="toggle(row)" /></template></el-table-column>
          <el-table-column label="操作" width="120"><template #default="{row}"><el-button link type="primary" @click="openEdit(row)">编辑</el-button><el-button link type="danger" @click="del(row)">删除</el-button></template></el-table-column>
        </el-table>
      </el-tab-pane>
    </el-tabs>
    <el-dialog v-model="edit.show" :title="edit.id?'编辑 FAQ':'新增 FAQ'" width="600px">
      <el-form label-position="top"><el-form-item label="问题"><el-input v-model="edit.question" /></el-form-item>
        <el-form-item label="答案"><el-input v-model="edit.answer" type="textarea" :autosize="{minRows:5}" /></el-form-item></el-form>
      <template #footer><el-button @click="edit.show=false">取消</el-button><el-button type="primary" @click="saveEdit">保存</el-button></template>
    </el-dialog>
  </div>`
};

/* ------------------------------------------------------------------ 知识缺口 */
const GapView = {
  setup() {
    const rows = ref([]); const status = ref(''); const depts = ref([]);
    const task = reactive({ show: false, row: null, dept: null, note: '' });
    async function load() { rows.value = await api.get('/api/gaps?status=' + status.value); }
    async function setStatus(r, s) { await api.put('/api/gaps/' + r.id, { status: s }); load(); }
    function openTask(r) { Object.assign(task, { show: true, row: r, dept: r.assignee_dept, note: r.task_note || `补充“${r.question}”相关的知识文档` }); }
    async function saveTask() { await api.put('/api/gaps/' + task.row.id, { status: 'task', task_note: task.note, assignee_dept: task.dept }); task.show = false; ElMessage.success('已转为补充任务'); load(); }
    onMounted(async () => { load(); depts.value = (await api.get('/api/depts')).flat; });
    return { rows, status, load, setStatus, task, openTask, saveTask, depts };
  },
  template: `
  <div class="page">
    <div class="page-head"><div><h2>知识缺口</h2><div class="muted">检索最高相似度低于阈值、或模型判断资料不足的问题。相似问题合并成一条，累计频次。</div></div></div>
    <div class="toolbar"><el-radio-group v-model="status" @change="load"><el-radio-button value="" label="">全部</el-radio-button><el-radio-button value="open" label="open">待处理</el-radio-button>
      <el-radio-button value="task" label="task">已转任务</el-radio-button><el-radio-button value="resolved" label="resolved">已解决</el-radio-button><el-radio-button value="ignored" label="ignored">已忽略</el-radio-button></el-radio-group></div>
    <el-table :data="rows" stripe>
      <el-table-column label="问题" min-width="260"><template #default="{row}"><b>{{row.question}}</b>
        <div class="variants" v-if="row.variants.length>1"><span v-for="v in row.variants.slice(0,6)" :key="v" class="vchip">{{v}}</span></div></template></el-table-column>
      <el-table-column prop="count" label="提问频次" width="90" align="right" sortable />
      <el-table-column label="最高相似度" width="100" align="right"><template #default="{row}">{{(row.max_score||0).toFixed(3)}}</template></el-table-column>
      <el-table-column label="提问部门" width="140"><template #default="{row}">{{row.depts.join('、')}}</template></el-table-column>
      <el-table-column prop="suggested_category" label="最近分类" width="100" />
      <el-table-column label="状态" width="150"><template #default="{row}"><el-tag size="small" :type="{open:'warning',task:'primary',resolved:'success',ignored:'info'}[row.status]">{{row.status_name}}</el-tag>
        <div v-if="row.status==='task'" class="muted small">{{row.assignee_name}}：{{row.task_note}}</div></template></el-table-column>
      <el-table-column prop="last_asked" label="最近提问" width="160" />
      <el-table-column label="操作" width="190" fixed="right"><template #default="{row}">
        <el-button link type="primary" @click="openTask(row)" v-if="row.status==='open'">转任务</el-button>
        <el-button link type="success" @click="setStatus(row,'resolved')" v-if="row.status!=='resolved'">已解决</el-button>
        <el-button link @click="setStatus(row,'ignored')" v-if="row.status==='open'">忽略</el-button>
        <el-button link @click="setStatus(row,'open')" v-if="row.status==='resolved'||row.status==='ignored'">重新打开</el-button></template></el-table-column>
    </el-table>
    <el-dialog v-model="task.show" title="转为补充任务" width="520px">
      <el-form label-width="80px"><el-form-item label="负责部门"><el-select v-model="task.dept" style="width:100%"><el-option v-for="d in depts" :key="d.id" :value="d.id" :label="d.name" /></el-select></el-form-item>
        <el-form-item label="任务说明"><el-input v-model="task.note" type="textarea" :autosize="{minRows:3}" /></el-form-item></el-form>
      <template #footer><el-button @click="task.show=false">取消</el-button><el-button type="primary" @click="saveTask">确定</el-button></template>
    </el-dialog>
  </div>`
};

/* ------------------------------------------------------------------ 运营看板 */
const C = { a: '#1f7a5c', b: '#4f8fd6', c: '#e0a03a', d: '#d0584f', e: '#8c7ae6', g: '#9aa5a1' };
const DashView = {
  setup() {
    const days = ref(7); const d = ref(null);
    const refs = { trend: ref(null), tokens: ref(null), latency: ref(null), outcome: ref(null) };
    const charts = [];
    async function load() {
      try { d.value = await api.get('/api/dashboard?days=' + days.value); await nextTick(); draw(); } catch (e) { toast(e); }
    }
    function chart(el) { let c = echarts.getInstanceByDom(el); if (!c) { c = echarts.init(el); charts.push(c); } return c; }
    function draw() {
      const s = d.value.series; const x = s.map(r => r.date.slice(5));
      const base = { grid: { left: 48, right: 16, top: 36, bottom: 28 }, tooltip: { trigger: 'axis' }, legend: { top: 0, right: 0, itemWidth: 12, itemHeight: 8 },
        xAxis: { type: 'category', data: x, axisLine: { lineStyle: { color: '#cfd8d4' } }, axisLabel: { color: '#6b7773' } },
        yAxis: { type: 'value', splitLine: { lineStyle: { color: '#eef2f0' } }, axisLabel: { color: '#6b7773' } } };
      chart(refs.trend.value).setOption({ ...base, series: [
        { name: '访问次数', type: 'line', smooth: true, data: s.map(r => r.pv), itemStyle: { color: C.a }, areaStyle: { color: 'rgba(31,122,92,.08)' } },
        { name: '独立人数', type: 'line', smooth: true, data: s.map(r => r.uv), itemStyle: { color: C.b } },
        { name: 'FAQ 命中', type: 'bar', barWidth: 10, data: s.map(r => r.cache_hits), itemStyle: { color: C.c } }] }, true);
      chart(refs.tokens.value).setOption({ ...base, series: [
        { name: '输入 Token', type: 'bar', stack: 't', data: s.map(r => r.prompt_tokens), itemStyle: { color: C.a } },
        { name: '输出 Token', type: 'bar', stack: 't', data: s.map(r => r.completion_tokens), itemStyle: { color: C.c } }] }, true);
      chart(refs.latency.value).setOption({ ...base, yAxis: { ...base.yAxis, name: 'ms', nameTextStyle: { color: '#6b7773' } }, series: [
        { name: '平均响应', type: 'line', smooth: true, data: s.map(r => r.avg_latency), itemStyle: { color: C.a } },
        { name: 'P95 响应', type: 'line', smooth: true, data: s.map(r => r.p95_latency), itemStyle: { color: C.d }, lineStyle: { type: 'dashed' } },
        { name: '平均首字', type: 'line', smooth: true, data: s.map(r => r.avg_ttft), itemStyle: { color: C.b } }] }, true);
      const o = d.value.outcomes; const names = { answered: '知识库回答', faq: 'FAQ 缓存', denied: '权限拦截', gap: '知识缺口' };
      const colors = { answered: C.a, faq: C.c, denied: C.d, gap: C.g };
      chart(refs.outcome.value).setOption({ tooltip: { trigger: 'item', formatter: '{b}：{c}（{d}%）' }, legend: { bottom: 0, itemWidth: 10, itemHeight: 10 },
        series: [{ type: 'pie', radius: ['48%', '72%'], center: ['50%', '44%'], label: { formatter: '{d}%' },
          data: Object.keys(o).map(k => ({ name: names[k] || k, value: o[k], itemStyle: { color: colors[k] } })) }] }, true);
    }
    const onResize = () => charts.forEach(c => c.resize());
    onMounted(() => { load(); window.addEventListener('resize', onResize); });
    onBeforeUnmount(() => { window.removeEventListener('resize', onResize); charts.forEach(c => c.dispose()); });
    const fmt = (n) => n >= 10000 ? (n / 10000).toFixed(1) + '万' : n;
    return { days, d, load, ...refs, fmt };
  },
  template: `
  <div class="page dash">
    <div class="page-head"><div><h2>运营看板</h2><div class="muted" v-if="d">统计区间 {{d.start}} 起，共 {{d.days}} 天。所有数字直接由问答日志计算，与“问答日志”页同一口径。</div></div>
      <el-radio-group v-model="days" @change="load"><el-radio-button :value="1" :label="1">今天</el-radio-button><el-radio-button :value="7" :label="7">近 7 天</el-radio-button><el-radio-button :value="30" :label="30">近 30 天</el-radio-button></el-radio-group></div>
    <template v-if="d">
      <div class="kpis">
        <div class="kpi"><div class="k">访问次数</div><div class="v">{{fmt(d.totals.pv)}}</div><div class="s">提问总次数</div></div>
        <div class="kpi"><div class="k">独立人数</div><div class="v">{{d.totals.uv}}</div><div class="s">提过问的员工</div></div>
        <div class="kpi"><div class="k">知识单元</div><div class="v">{{d.totals.docs}}</div><div class="s">{{d.totals.chunks}} 个可检索切片</div></div>
        <div class="kpi"><div class="k">Token 消耗</div><div class="v">{{fmt(d.totals.tokens)}}</div><div class="s">输入 + 输出</div></div>
        <div class="kpi"><div class="k">平均响应</div><div class="v">{{d.totals.avg_latency}}<small>ms</small></div><div class="s">P95 {{d.totals.p95_latency}} ms · 首字 {{d.totals.avg_ttft}} ms</div></div>
        <div class="kpi"><div class="k">FAQ 命中率</div><div class="v">{{(d.totals.cache_hit_rate*100).toFixed(1)}}<small>%</small></div><div class="s">已发布 {{d.totals.faqs}} 条 · 待审 {{d.totals.faq_pending}}</div></div>
        <div class="kpi warn"><div class="k">待处理缺口</div><div class="v">{{d.totals.gaps_open}}</div><div class="s">含已转任务</div></div>
      </div>
      <div class="grid2">
        <div class="panel"><div class="ph">访问趋势</div><div ref="trend" class="chart"></div></div>
        <div class="panel"><div class="ph">Token 消耗</div><div ref="tokens" class="chart"></div></div>
        <div class="panel"><div class="ph">响应时间</div><div ref="latency" class="chart"></div></div>
        <div class="panel"><div class="ph">问答结果分布</div><div ref="outcome" class="chart"></div></div>
      </div>
      <div class="grid3">
        <div class="panel"><div class="ph">常见问题榜 <span class="muted small">相似问题合并计数</span></div>
          <div v-for="(q,i) in d.hot_questions" :key="i" class="rank"><span class="ri" :class="{top:i<3}">{{i+1}}</span><span class="rt">{{q.question}}</span><span class="muted small" v-if="q.variants>1">{{q.variants}} 种问法</span><b>{{q.count}}</b></div>
          <div v-if="!d.hot_questions.length" class="empty">暂无数据</div></div>
        <div class="panel"><div class="ph">知识热度榜 <span class="muted small">被回答引用次数</span></div>
          <div v-for="(x,i) in d.hot_docs" :key="x.doc_id" class="rank"><span class="ri" :class="{top:i<3}">{{i+1}}</span><span class="rt">{{x.title}}</span><span class="muted small">{{x.category}}</span><b>{{x.count}}</b></div>
          <div v-if="!d.hot_docs.length" class="empty">暂无数据</div></div>
        <div class="panel"><div class="ph">各部门提问量</div>
          <div v-for="x in d.depts" :key="x.name" class="bar-row"><span class="bn">{{x.name}}</span><div class="bt"><div class="bf" :style="{width: (100*x.count/Math.max(...d.depts.map(y=>y.count)))+'%'}"></div></div><b>{{x.count}}</b></div>
          <div v-if="!d.depts.length" class="empty">暂无数据</div></div>
      </div>
    </template>
  </div>`
};

/* ------------------------------------------------------------------ 问答日志 */
const LogView = {
  setup() {
    const f = reactive({ outcome: '', keyword: '', user_id: null, days: 7, page: 1, size: 20 });
    const data = ref({ total: 0, items: [] }); const users = ref([]); const det = ref(null); const show = ref(false);
    async function load() { const qs = new URLSearchParams(Object.fromEntries(Object.entries(f).filter(([k, v]) => v !== null && v !== ''))); data.value = await api.get('/api/logs?' + qs); }
    async function open(r) { det.value = await api.get('/api/logs/' + r.id); show.value = true; }
    onMounted(async () => { load(); users.value = await api.get('/api/users'); });
    return { f, data, load, users, det, show, open, OUTCOME, renderAnswer };
  },
  template: `
  <div class="page">
    <div class="page-head"><div><h2>问答日志</h2><div class="muted">每次提问的改写、召回、权限过滤、引用、Token 和耗时都有记录，可追溯。</div></div></div>
    <div class="toolbar">
      <el-select v-model="f.days" style="width:110px" @change="f.page=1;load()"><el-option :value="1" label="今天" /><el-option :value="7" label="近 7 天" /><el-option :value="30" label="近 30 天" /><el-option :value="0" label="全部" /></el-select>
      <el-select v-model="f.outcome" clearable placeholder="全部结果" style="width:130px" @change="f.page=1;load()"><el-option v-for="(v,k) in OUTCOME" :key="k" :value="k" :label="v[0]" /></el-select>
      <el-select v-model="f.user_id" clearable filterable placeholder="全部人员" style="width:140px" @change="f.page=1;load()"><el-option v-for="u in users" :key="u.id" :value="u.id" :label="u.name" /></el-select>
      <el-input v-model="f.keyword" placeholder="问题关键词" clearable style="width:200px" @change="f.page=1;load()" />
      <span class="muted small">共 {{data.total}} 条</span></div>
    <el-table :data="data.items" stripe @row-click="open" class="clickable">
      <el-table-column prop="created_at" label="时间" width="160" />
      <el-table-column label="提问人" width="150"><template #default="{row}">{{row.user_name}}<div class="muted small">{{row.dept_name}}</div></template></el-table-column>
      <el-table-column prop="question" label="问题" min-width="260" />
      <el-table-column label="结果" width="100"><template #default="{row}"><el-tag size="small" :type="OUTCOME[row.outcome]?.[1]" effect="plain">{{OUTCOME[row.outcome]?.[0]}}</el-tag></template></el-table-column>
      <el-table-column label="相似度" width="80" align="right"><template #default="{row}">{{(row.top_score||0).toFixed(2)}}</template></el-table-column>
      <el-table-column label="Token" width="100" align="right"><template #default="{row}">{{row.prompt_tokens + row.completion_tokens}}</template></el-table-column>
      <el-table-column label="首字 / 总耗时" width="130" align="right"><template #default="{row}">{{row.ttft_ms}} / {{row.latency_ms}} ms</template></el-table-column>
      <el-table-column label="反馈" width="60"><template #default="{row}">{{row.feedback===1?'有用':row.feedback===-1?'没用':''}}</template></el-table-column>
    </el-table>
    <el-pagination style="margin-top:10px" layout="prev, pager, next" :total="data.total" :page-size="f.size" v-model:current-page="f.page" @current-change="load" />
    <el-drawer v-model="show" title="问答详情" size="50%">
      <template v-if="det">
        <el-descriptions :column="2" border size="small">
          <el-descriptions-item label="问题" :span="2">{{det.question}}</el-descriptions-item>
          <el-descriptions-item label="检索问题" :span="2">{{det.rewritten}}</el-descriptions-item>
          <el-descriptions-item label="结果">{{OUTCOME[det.outcome]?.[0]}}</el-descriptions-item><el-descriptions-item label="最高相似度">{{(det.top_score||0).toFixed(3)}}</el-descriptions-item>
          <el-descriptions-item label="Token">{{det.prompt_tokens}} + {{det.completion_tokens}}</el-descriptions-item><el-descriptions-item label="首字 / 总耗时">{{det.ttft_ms}} / {{det.latency_ms}} ms</el-descriptions-item>
        </el-descriptions>
        <h4>回答</h4><div class="answer box" v-html="renderAnswer(det.answer)"></div>
        <h4>有权召回（{{det.allowed.length}}）</h4><div v-for="c in det.allowed" :key="c.id" class="mini">#{{c.id}} {{c.title}} › {{c.section}}</div>
        <h4>权限过滤（{{det.denied.length}}）</h4><div v-for="c in det.denied" :key="c.id" class="mini err">#{{c.id}} {{c.title}} › {{c.section}}</div>
        <div v-if="!det.denied.length" class="muted small">无</div>
        <h4>引用（{{det.citations.length}}）</h4><div v-for="c in det.citations" :key="c.n" class="mini">[{{c.n}}] {{c.title}} › {{c.section}}</div>
      </template>
    </el-drawer>
  </div>`
};

/* ------------------------------------------------------------------ 组织与权限 */
const OrgView = {
  setup() {
    const tab = ref('dept'); const org = ref({ depts: [], flatDepts: [], roles: [], users: [] }); const perms = ref([]); const audit = ref([]);
    const role = ref(null);
    const ud = reactive({ show: false, form: {} });
    async function load() { org.value = await loadOrg(); perms.value = await api.get('/api/permissions'); if (role.value) role.value = org.value.roles.find(r => r.id === role.value.id); }
    async function addDept(parent) {
      const { value } = await ElMessageBox.prompt(parent ? `在「${parent.name}」下新增部门` : '新增顶级部门', '新增部门', { inputPattern: /\S+/, inputErrorMessage: '名称不能为空' });
      await api.post('/api/depts', { name: value, parent_id: parent ? parent.id : null }); load();
    }
    async function renameDept(d) {
      const { value } = await ElMessageBox.prompt('部门名称', '编辑部门', { inputValue: d.name });
      await api.put('/api/depts/' + d.id, { name: value, parent_id: d.parent_id }); load();
    }
    async function delDept(d) { try { await ElMessageBox.confirm(`删除部门「${d.name}」？`, '确认', { type: 'warning' }); await api.del('/api/depts/' + d.id); load(); } catch (e) { if (e !== 'cancel') toast(e); } }
    async function saveRole() { try { await api.put('/api/roles/' + role.value.id, { name: role.value.name, permissions: role.value.permissions }); ElMessage.success('已保存，相关用户重新进入页面后生效'); load(); } catch (e) { toast(e); } }
    async function addRole() { const { value } = await ElMessageBox.prompt('角色名称', '新增角色'); await api.post('/api/roles', { name: value, permissions: ['chat:use', 'kb:view'] }); load(); }
    async function delRole(r) { try { await ElMessageBox.confirm(`删除角色「${r.name}」？`, '确认', { type: 'warning' }); await api.del('/api/roles/' + r.id); role.value = null; load(); } catch (e) { if (e !== 'cancel') toast(e); } }
    function openUser(u) {
      ud.form = u ? { id: u.id, username: u.username, name: u.name, title: u.title, dept_id: u.dept_id, role_ids: u.roles.map(r => r.id), status: u.status, password: '' }
        : { username: '', name: '', title: '', dept_id: null, role_ids: [], status: 'active', password: '123456' };
      ud.show = true;
    }
    async function saveUser() {
      try { if (ud.form.id) await api.put('/api/users/' + ud.form.id, ud.form); else await api.post('/api/users', ud.form); ud.show = false; ElMessage.success('已保存'); load(); }
      catch (e) { toast(e); }
    }
    const deptTree = computed(() => { const m = n => ({ value: n.id, label: n.name, children: (n.children || []).map(m) }); return org.value.depts.map(m); });
    async function loadAudit() { audit.value = await api.get('/api/audit'); }
    watch(tab, t => { if (t === 'audit') loadAudit(); });
    onMounted(load);
    return { tab, org, perms, role, addDept, renameDept, delDept, saveRole, addRole, delRole, ud, openUser, saveUser, deptTree, audit };
  },
  template: `
  <div class="page">
    <div class="page-head"><div><h2>组织与权限</h2><div class="muted">部门树决定部门维度的数据权限（给某部门授权，对其下级部门同样生效）；角色决定菜单和按钮级功能权限。</div></div></div>
    <el-tabs v-model="tab">
      <el-tab-pane label="部门" name="dept">
        <div class="toolbar"><el-button type="primary" plain @click="addDept(null)">新增顶级部门</el-button></div>
        <el-tree :data="org.depts" node-key="id" default-expand-all :props="{label:'name',children:'children'}" class="dept-tree" :expand-on-click-node="false">
          <template #default="{data}"><div class="tree-node"><span>{{data.name}}</span><span class="muted small">{{data.users}} 人</span><span class="sp"></span>
            <el-button link size="small" type="primary" @click="addDept(data)">新增下级</el-button><el-button link size="small" @click="renameDept(data)">重命名</el-button>
            <el-button link size="small" type="danger" @click="delDept(data)">删除</el-button></div></template></el-tree>
      </el-tab-pane>
      <el-tab-pane label="角色与功能权限" name="role">
        <div class="role-wrap">
          <div class="role-list"><div v-for="r in org.roles" :key="r.id" class="role-it" :class="{on: role && role.id===r.id}" @click="role=JSON.parse(JSON.stringify(r))">
            <b>{{r.name}}</b><span class="muted small">{{r.users}} 人 · {{r.permissions.length}} 项权限</span></div>
            <el-button link type="primary" @click="addRole">+ 新增角色</el-button></div>
          <div class="role-edit" v-if="role">
            <el-form label-width="80px"><el-form-item label="角色名称"><el-input v-model="role.name" style="width:260px" /></el-form-item>
              <el-form-item label="功能权限"><el-checkbox-group v-model="role.permissions" class="perm-grid">
                <el-checkbox v-for="p in perms" :key="p.code" :value="p.code" :label="p.code">{{p.name}} <span class="muted small">{{p.code}}</span></el-checkbox></el-checkbox-group></el-form-item>
              <el-form-item><el-button type="primary" @click="saveRole">保存</el-button><el-button type="danger" plain @click="delRole(role)" v-if="role.code!=='sys_admin'">删除角色</el-button></el-form-item></el-form>
          </div>
          <div v-else class="empty" style="flex:1">选择左侧角色查看和分配权限</div>
        </div>
      </el-tab-pane>
      <el-tab-pane label="用户" name="user">
        <div class="toolbar"><el-button type="primary" plain @click="openUser(null)">新增用户</el-button></div>
        <el-table :data="org.users" stripe>
          <el-table-column prop="name" label="姓名" width="100" /><el-table-column prop="username" label="用户名" width="130" />
          <el-table-column prop="dept_name" label="部门" width="130" /><el-table-column prop="title" label="岗位" width="140" />
          <el-table-column label="角色" min-width="160"><template #default="{row}"><span v-for="r in row.roles" :key="r.id" class="acl-chip">{{r.name}}</span></template></el-table-column>
          <el-table-column label="状态" width="80"><template #default="{row}"><el-tag size="small" :type="row.status==='active'?'success':'info'">{{row.status==='active'?'正常':'停用'}}</el-tag></template></el-table-column>
          <el-table-column label="操作" width="80"><template #default="{row}"><el-button link type="primary" @click="openUser(row)">编辑</el-button></template></el-table-column>
        </el-table>
      </el-tab-pane>
      <el-tab-pane label="操作审计" name="audit">
        <el-table :data="audit" stripe height="calc(100vh - 250px)">
          <el-table-column prop="created_at" label="时间" width="170" /><el-table-column prop="user_name" label="操作人" width="100" />
          <el-table-column prop="action" label="操作" width="140" /><el-table-column prop="target" label="对象" width="100" /><el-table-column prop="detail" label="详情" min-width="300" show-overflow-tooltip />
        </el-table>
      </el-tab-pane>
    </el-tabs>
    <el-dialog v-model="ud.show" :title="ud.form.id?'编辑用户':'新增用户'" width="520px">
      <el-form label-width="80px">
        <el-form-item label="用户名"><el-input v-model="ud.form.username" :disabled="!!ud.form.id" /></el-form-item>
        <el-form-item label="姓名"><el-input v-model="ud.form.name" /></el-form-item>
        <el-form-item label="岗位"><el-input v-model="ud.form.title" /></el-form-item>
        <el-form-item label="部门"><el-tree-select v-model="ud.form.dept_id" :data="deptTree" check-strictly :render-after-expand="false" style="width:100%" /></el-form-item>
        <el-form-item label="角色"><el-select v-model="ud.form.role_ids" multiple style="width:100%"><el-option v-for="r in org.roles" :key="r.id" :value="r.id" :label="r.name" /></el-select></el-form-item>
        <el-form-item label="状态"><el-radio-group v-model="ud.form.status"><el-radio value="active" label="active">正常</el-radio><el-radio value="disabled" label="disabled">停用</el-radio></el-radio-group></el-form-item>
        <el-form-item :label="ud.form.id?'重置密码':'初始密码'"><el-input v-model="ud.form.password" :placeholder="ud.form.id?'不改请留空':''" /></el-form-item>
      </el-form>
      <template #footer><el-button @click="ud.show=false">取消</el-button><el-button type="primary" @click="saveUser">保存</el-button></template>
    </el-dialog>
  </div>`
};

/* ------------------------------------------------------------------ 外框 */
const MENU = [
  { key: 'chat', label: '智能问答', icon: 'ChatDotRound', perm: 'chat:use', comp: ChatView },
  { key: 'docs', label: '知识管理', icon: 'Files', perm: 'kb:view', comp: DocsView },
  { key: 'aclsim', label: '权限模拟', icon: 'Lock', perm: 'kb:acl', comp: AclSimView },
  { key: 'search', label: '检索测试', icon: 'Search', perm: 'kb:edit', comp: SearchTestView },
  { key: 'faq', label: 'FAQ 沉淀', icon: 'Collection', perm: 'faq:review', comp: FaqView },
  { key: 'gaps', label: '知识缺口', icon: 'Warning', perm: 'gap:manage', comp: GapView },
  { key: 'dash', label: '运营看板', icon: 'DataLine', perm: 'dash:view', comp: DashView },
  { key: 'logs', label: '问答日志', icon: 'Document', perm: 'log:view', comp: LogView },
  { key: 'org', label: '组织与权限', icon: 'OfficeBuilding', perm: 'org:manage', comp: OrgView },
];

const App = {
  components: { LoginView },
  setup() {
    const menu = computed(() => MENU.filter(m => can(m.perm)));
    const current = computed(() => (menu.value.find(m => m.key === store.page) || menu.value[0] || {}).comp);
    onMounted(async () => {
      if (store.token) {
        try { store.user = await api.get('/api/me'); store.system = await api.get('/api/system'); const h = location.hash.slice(1); if (h) store.page = h; }
        catch (e) { logout(); }
      }
    });
    watch(() => store.page, p => { location.hash = p; });
    function doLogout() { logout(); }
    return { store, menu, current, doLogout };
  },
  template: `
  <LoginView v-if="!store.user" />
  <div v-else class="layout">
    <header class="top">
      <div class="brand"><div class="logo sm">禾</div><span>青禾优选 · 客服知识库</span></div>
      <nav class="nav"><a v-for="m in menu" :key="m.key" :class="{on: store.page===m.key}" @click="store.page=m.key"><el-icon><component :is="m.icon" /></el-icon>{{m.label}}</a></nav>
      <div class="me">
        <el-tooltip v-if="store.system" :content="store.system.llm_online ? ('模型：' + store.system.llm_model + ' · 向量：' + store.system.embed_model) : '未配置 LLM_API_KEY，回答为原文摘录'">
          <span class="model" :class="{off: !store.system.llm_online}"><i></i>{{store.system.llm_online ? store.system.llm_model : '离线模式'}}</span></el-tooltip>
        <el-dropdown><span class="who">{{store.user.name}}<small>{{store.user.dept_name}} · {{store.user.roles.map(r=>r.name).join('、')}}</small></span>
          <template #dropdown><el-dropdown-menu><el-dropdown-item disabled>{{store.user.title}}</el-dropdown-item><el-dropdown-item divided @click="doLogout">退出登录</el-dropdown-item></el-dropdown-menu></template></el-dropdown>
      </div>
    </header>
    <main class="main"><component :is="current" :key="store.page" /></main>
  </div>`
};

const app = createApp(App);
app.use(ElementPlus, { locale: ElementPlusLocaleZhCn });
for (const [k, c] of Object.entries(ElementPlusIconsVue)) app.component(k, c);
app.mount('#app');
