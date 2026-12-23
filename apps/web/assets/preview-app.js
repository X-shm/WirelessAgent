(async () => {
  const $ = (selector, root = document) => root.querySelector(selector);
  const $$ = (selector, root = document) => [...root.querySelectorAll(selector)];
  const API = '/api';
  // One page load is one visit. Client events cannot register a login.
  function visitorId() {
    const key = 'wa_visitor_v1';
    let id = localStorage.getItem(key);
    if (!id) {
      id = crypto.randomUUID();
      localStorage.setItem(key, id);
    }
    return id;
  }
  async function countVisit() {
    const id = visitorId();
    await fetch(API + '/analytics/visit', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      keepalive: true, body: JSON.stringify({ visitor_id: id })
    });
  }
  countVisit().catch(() => {});
  const TOKEN_KEY = 'token';
  const LEGACY_CONV_KEY = 'wa_preview_conversations_v2';
  const CONV_KEY = 'wa_conversation_meta_v3';
  const ACTIVE_KEY = 'wa_preview_active_v2';
  const PROJECT_KEY = 'wa_preview_projects_v1';
  const SESSION_MODES_KEY = 'wa_preview_session_modes_v1';
  const now = () => Date.now();
  const loadJSON = (key, fallback) => {
    try { const value = JSON.parse(localStorage.getItem(key)); return value ?? fallback; }
    catch (_) { return fallback; }
  };
  function readToken() { return localStorage.getItem(TOKEN_KEY) || sessionStorage.getItem(TOKEN_KEY); }
  function saveToken(token, persistent) {
    if (persistent) { localStorage.setItem(TOKEN_KEY, token); sessionStorage.removeItem(TOKEN_KEY); }
    else { sessionStorage.setItem(TOKEN_KEY, token); localStorage.removeItem(TOKEN_KEY); }
  }
  function clearToken() { localStorage.removeItem(TOKEN_KEY); sessionStorage.removeItem(TOKEN_KEY); }
  function saveUserRecord(user) {
    const target = state.isGuest ? sessionStorage : localStorage;
    target.setItem('user', JSON.stringify(user));
  }
  let interrupted = null;
  const state = {
    token: readToken(),
    isGuest: !localStorage.getItem(TOKEN_KEY) && !!sessionStorage.getItem(TOKEN_KEY),
    user: { display_name: '游客', email: '' },
    avatarColor: localStorage.getItem('profile_avatar_color') || '#d65c2d',
    sessionModes: loadJSON(SESSION_MODES_KEY, {}),
    attachments: { chat: [], work: [] },
    conversations: [],
    active: loadJSON(ACTIVE_KEY, { chat: null, work: null }),
    projects: [],
    activeProject: null,
    activeWorkspaceProject: null,
    workTool: null,
    projectsCollapsed: false,
    historyCollapsed: false,
    currentView: 'chat',
    secondaryMode: 'chat'
  };
  async function heartbeat() {
    if (!state.token || interrupted || !state.user.user_id || document.hidden) return;
    try {
      await fetch(API + '/analytics/heartbeat', {
        method: 'POST', headers: { Authorization: 'Bearer ' + state.token, 'Content-Type': 'application/json' },
        body: JSON.stringify({ visitor_id: visitorId() })
      });
    } catch (_) { /* Monitoring must not interrupt the workspace. */ }
  }
  setInterval(heartbeat, 30000);
  document.addEventListener('visibilitychange', heartbeat);
  if (!Array.isArray(state.conversations)) state.conversations = [];
  if (!state.active || typeof state.active !== 'object') state.active = { chat: null, work: null };
  const modes = {
    chat: {
      view: $('#view-chat'), input: $('#view-chat textarea'), send: $('#view-chat .send'),
      messages: $('#chatMessages'), title: $('#chatConversationTitle'), menuBtn: $('#chatMenuBtn'), menu: $('#chatMenu')
    },
    work: {
      view: $('#view-work'), input: $('#view-work textarea'), send: $('#view-work .send'),
      messages: $('#workMessages'), title: $('#workConversationTitle'), menuBtn: $('#workMenuBtn'), menu: $('#workMenu')
    }
  };
  const ui = {
    sidebar: $('#sidebar'), secondary: $('#secondarySidebar'), secondaryTitle: $('#secondaryTitle'),
    secondarySub: $('.secondary-sub'), history: $('#historyList'), togglePrimary: $('#togglePrimary'),
    toggleSecondary: $('#toggleSecondary'), openSecondaryRail: $('#openSecondaryRail'), overlay: $('#mobileOverlay'),
    menuBtn: $('#menuBtn'), pageTitle: $('#pageTitle'), newChat: $('#newChatBtn'), projectSection: $('#projectSection'), projectList: $('#projectList'), newProjectBtn: $('#newProjectBtn'), historyLabel: $('#historyLabel'), toggleProjectsAll: $('#toggleProjectsAll'), toggleHistoryAll: $('#toggleHistoryAll')
  };
  function saveState() {
    // The server owns message history. Do not replace legacy text with an empty loading state.
    if (interrupted) return;
    try {
      const metadata = state.conversations.map(({id, mode, pinned}) => ({id, mode, pinned}));
      localStorage.setItem(CONV_KEY, JSON.stringify(metadata));
      localStorage.setItem(ACTIVE_KEY, JSON.stringify(state.active));
    } catch (_) { /* A full browser cache must not prevent sending. */ }
  }
  function saveProjects() {
    localStorage.setItem(PROJECT_KEY, JSON.stringify(state.projects));
  }
  function renderProjectDetail(projectId) {
    const project = state.projects.find(item => item.id === projectId);
    if (!project) { show('workspace'); return; }
    state.activeProject = project.id;
    const title = $('#projectDetailTitle');
    const desc = $('#projectDetailDesc');
    const count = $('#projectConvCount');
    const updated = $('#projectUpdatedAt');
    const list = $('#projectConversationList');
    if (title) title.textContent = project.title;
    if (desc) desc.textContent = '项目下的工作对话、文件和任务会集中在这里。';
    const conversations = state.conversations
      .filter(conv => conv.mode === 'work' && conv.projectId === project.id && conv.messages.length > 0)
      .sort((a, b) => Number(b.pinned) - Number(a.pinned) || b.updatedAt - a.updatedAt);
    if (count) count.textContent = conversations.length + ' 个对话';
    if (updated) updated.textContent = '更新于 ' + formatTime(project.updatedAt);
    if (!list) return;
    list.innerHTML = '';
    if (!conversations.length) {
      const empty = document.createElement('div');
      empty.className = 'workspace-empty';
      empty.textContent = '这个项目下还没有对话，请点击项目旁的 + 新建。';
      list.appendChild(empty);
      return;
    }
    conversations.forEach(conv => {
      const row = document.createElement('div');
      row.className = 'project-detail-row';
      const main = document.createElement('div');
      main.className = 'project-detail-main';
      const name = document.createElement('div');
      name.className = 'project-detail-title';
      name.textContent = (conv.pinned ? '📌 ' : '') + conv.title;
      const meta = document.createElement('div');
      meta.className = 'project-detail-meta';
      meta.textContent = (conv.messages.length) + ' 条消息 · ' + formatTime(conv.updatedAt);
      main.appendChild(name);
      main.appendChild(meta);
      const open = document.createElement('button');
      open.className = 'project-detail-open';
      open.textContent = '继续对话';
      open.addEventListener('click', () => {
        state.active.work = conv.id;
        saveState();
        show('work');
      });
      row.appendChild(main);
      row.appendChild(open);
      list.appendChild(row);
    });
  }
  function showProject(projectId) {
    show('project');
    renderProjectDetail(projectId);
  }
    async function loadPapers(query = '') {
    const list = $('#paperList');
    if (!list) return;
    list.innerHTML = '<div class="workspace-empty">加载中…</div>';
    try {
      await ensureToken();
      const params = new URLSearchParams({ limit: '20' });
      if (query.trim()) params.set('q', query.trim());
      const res = await fetch(API + '/papers/?' + params.toString(), { headers: { Authorization: 'Bearer ' + state.token } });
      if (!res.ok) throw new Error('论文加载失败');
      const rows = await res.json();
      list.innerHTML = '';
      if (!rows.length) {
        list.innerHTML = '<div class="workspace-empty">暂无论文数据，请稍后刷新。</div>';
        return;
      }
      rows.forEach(paper => {
        const card = document.createElement('article');
        card.className = 'paper-card';
        const title = document.createElement('h3');
        title.textContent = paper.title_zh || paper.title;
        const meta = document.createElement('div');
        meta.className = 'paper-meta';
        meta.innerHTML = '<span class="paper-tag">' + escapeHtml(paper.primary_category || 'arXiv') + '</span><span>' + escapeHtml(paper.published || '') + '</span><span>' + escapeHtml((paper.authors || []).slice(0, 3).join('、')) + '</span>';
        const abstract = document.createElement('p');
        abstract.className = 'paper-abstract';
        abstract.textContent = paper.abstract_zh || paper.abstract || '';
        const foot = document.createElement('div');
        foot.className = 'paper-foot';
        const actions = document.createElement('div');
        actions.className = 'paper-actions';
        if (paper.link) {
          const open = document.createElement('a');
          open.href = paper.link;
          open.target = '_blank';
          open.rel = 'noopener';
          open.className = 'paper-action';
          open.textContent = '打开原文';
          actions.appendChild(open);
        }
        const ask = document.createElement('button');
        ask.className = 'text-btn paper-action';
        ask.textContent = '与虚拟作者对话';
        ask.addEventListener('click', () => openPaperAsk(paper));
        actions.appendChild(ask);
        foot.appendChild(actions);
        card.appendChild(title);
        card.appendChild(meta);
        card.appendChild(abstract);
        card.appendChild(foot);
        list.appendChild(card);
      });
    } catch (error) {
      console.error(error);
      list.innerHTML = '<div class="workspace-empty">论文加载失败，请稍后重试。</div>';
    }
  }
  function openPaperAsk(paper) {
    const backdrop = document.createElement('div');
    backdrop.className = 'modal-backdrop open';
    const modal = document.createElement('div');
    modal.className = 'modal';
    const head = document.createElement('div');
    head.className = 'modal-head';
    head.innerHTML = '<div><div class="settings-title">' + escapeHtml(paper.title_zh || paper.title) + '</div><p>与虚拟作者对话</p></div>';
    const close = document.createElement('button');
    close.className = 'close-btn';
    close.textContent = '×';
    head.appendChild(close);
    const answer = document.createElement('div');
    answer.className = 'paper-answer';
    answer.textContent = '输入问题后开始对话。';
    const form = document.createElement('form');
    form.className = 'paper-ask-form';
    form.innerHTML = '<input placeholder="输入你想问的问题…"><button type="submit">提问</button>';
    modal.appendChild(head);
    modal.appendChild(answer);
    modal.appendChild(form);
    backdrop.appendChild(modal);
    document.body.appendChild(backdrop);
    close.addEventListener('click', () => backdrop.remove());
    backdrop.addEventListener('click', event => { if (event.target === backdrop) backdrop.remove(); });
    form.addEventListener('submit', async event => {
      event.preventDefault();
      const input = form.querySelector('input');
      const question = input.value.trim();
      if (!question) return;
      input.value = '';
      answer.textContent = '正在思考…';
      try {
        await ensureToken();
        const res = await fetch(API + '/papers/' + encodeURIComponent(paper.arxiv_id) + '/ask', {
          method: 'POST',
          headers: { Authorization: 'Bearer ' + state.token, 'Content-Type': 'application/json' },
          body: JSON.stringify({ question })
        });
        if (!res.ok || !res.body) throw new Error('论文问答失败');
        const reader = res.body.getReader();
        const decoder = new TextDecoder();
        let buffer = '';
        let text = '';
        while (true) {
          const { done, value } = await reader.read();
          if (done) break;
          buffer += decoder.decode(value, { stream: true });
          const lines = buffer.split('\n');
          buffer = lines.pop() || '';
          for (const line of lines) {
            const trimmed = line.trim();
            if (!trimmed.startsWith('data:')) continue;
            try {
              const item = JSON.parse(trimmed.slice(5).trim());
              if (item.token) { text += item.token; answer.textContent = text; }
              if (item.error) { text += '\n\n⚠️ ' + item.error; answer.textContent = text; }
            } catch (_) {}
          }
        }
      } catch (error) {
        console.error(error);
        answer.textContent = '⚠️ 论文问答暂时不可用，请稍后重试。';
      }
    });
  }
    async function loadLibraryFiles() {
    const list = $('#libraryFileList');
    if (!list) return;
    list.innerHTML = '<div class="workspace-empty">加载中…</div>';
    try {
      await ensureToken();
      const res = await fetch(API + '/library/files', { headers: { Authorization: 'Bearer ' + state.token } });
      if (!res.ok) throw new Error('资料库加载失败');
      const files = await res.json();
      list.innerHTML = '';
      if (!files.length) {
        list.innerHTML = '<div class="workspace-empty">资料库暂无文件</div>';
        return;
      }
      files.forEach(file => {
        const row = document.createElement('div');
        row.className = 'file-row';
        const icon = document.createElement('div');
        icon.className = 'file-icon';
        icon.textContent = (file.filename.split('.').pop() || 'FILE').slice(0, 4).toUpperCase();
        const info = document.createElement('div');
        info.style.minWidth = '0';
        info.style.flex = '1';
        const name = document.createElement('div');
        name.className = 'file-name';
        name.textContent = file.filename;
        const meta = document.createElement('div');
        meta.className = 'file-meta';
        meta.textContent = formatBytes(file.size) + ' · ' + formatTime(Date.parse(file.created_at));
        info.appendChild(name);
        info.appendChild(meta);
        const actions = document.createElement('div');
        actions.className = 'file-actions';
        const preview = document.createElement('button');
        preview.className = 'text-btn';
        preview.textContent = '预览';
        preview.addEventListener('click', () => previewLibraryFile(file));
        const download = document.createElement('button');
        download.className = 'text-btn';
        download.textContent = '下载';
        download.addEventListener('click', () => downloadLibraryFile(file));
        const remove = document.createElement('button');
        remove.className = 'text-btn';
        remove.textContent = '删除';
        remove.addEventListener('click', async () => {
          if (!confirm('确定删除这个文件吗？')) return;
          const del = await fetch(API + '/library/files/' + file.id, { method: 'DELETE', headers: { Authorization: 'Bearer ' + state.token } });
          if (del.ok) loadLibraryFiles(); else alert('删除失败');
        });
        actions.appendChild(preview);
        actions.appendChild(download);
        actions.appendChild(remove);
        row.appendChild(icon);
        row.appendChild(info);
        row.appendChild(actions);
        list.appendChild(row);
      });
    } catch (error) {
      console.error(error);
      list.innerHTML = '<div class="workspace-empty">资料库加载失败，请稍后重试</div>';
    }
  }
  function uploadWithProgress(url, form, onProgress) {
    return new Promise((resolve, reject) => {
      const xhr = new XMLHttpRequest();
      xhr.open('POST', url);
      xhr.setRequestHeader('Authorization', 'Bearer ' + state.token);
      xhr.upload.onprogress = event => { if (event.lengthComputable && onProgress) onProgress(Math.round((event.loaded / event.total) * 100)); };
      xhr.onload = () => {
        try { resolve({ status: xhr.status, data: JSON.parse(xhr.responseText || '{}') }); }
        catch (_) { resolve({ status: xhr.status, data: {} }); }
      };
      xhr.onerror = () => reject(new Error('上传失败'));
      xhr.send(form);
    });
  }
  function downloadWithProgress(url, onProgress) {
    return new Promise((resolve, reject) => {
      const xhr = new XMLHttpRequest();
      xhr.open('GET', url);
      xhr.setRequestHeader('Authorization', 'Bearer ' + state.token);
      xhr.responseType = 'blob';
      xhr.onprogress = event => { if (event.lengthComputable && onProgress) onProgress(Math.round((event.loaded / event.total) * 100)); };
      xhr.onload = () => { if (xhr.status >= 200 && xhr.status < 300) resolve({ blob: xhr.response, contentType: xhr.getResponseHeader('Content-Type') || '' }); else reject(new Error('请求失败')); };
      xhr.onerror = () => reject(new Error('网络错误'));
      xhr.send();
    });
  }
  async function openFilePreview(file, source = 'library') {
    try {
      await ensureToken();
      const base = source === 'library' ? '/library/files/' : '/files/';
      const url = API + base + file.id + '/content';
      const backdrop = document.createElement('div');
      backdrop.className = 'modal-backdrop open';
      const modal = document.createElement('div');
      modal.className = 'modal';
      const head = document.createElement('div');
      head.className = 'modal-head';
      head.innerHTML = '<div><div class="settings-title">' + escapeHtml(file.filename || file.name) + '</div><p class="file-preview-status">文件预览 · 加载中 0%</p></div>';
      const close = document.createElement('button');
      close.className = 'close-btn';
      close.textContent = '×';
      head.appendChild(close);
      const body = document.createElement('div');
      body.className = 'file-preview-body';
      body.innerHTML = '<div class="workspace-empty">正在加载文件…</div>';
      const actions = document.createElement('div');
      actions.className = 'file-preview-actions';
      const download = document.createElement('button');
      download.className = 'primary-btn';
      download.textContent = '下载文件';
      actions.appendChild(download);
      modal.appendChild(head);
      modal.appendChild(body);
      modal.appendChild(actions);
      backdrop.appendChild(modal);
      document.body.appendChild(backdrop);
      const status = modal.querySelector('.file-preview-status');
      const result = await downloadWithProgress(url, pct => {
        if (status) status.textContent = '文件预览 · 加载中 ' + pct + '%';
      });
      const blob = result.blob;
      const contentType = result.contentType || blob.type || '';
      const objectUrl = URL.createObjectURL(blob);
      body.innerHTML = '';
      if (contentType.startsWith('image/')) {
        const image = document.createElement('img');
        image.src = objectUrl;
        image.alt = file.filename || file.name;
        body.appendChild(image);
      } else if (contentType.includes('pdf') || (file.filename || '').toLowerCase().endsWith('.pdf')) {
        const frame = document.createElement('iframe');
        frame.src = objectUrl;
        body.appendChild(frame);
      } else if (contentType.startsWith('text/') || ['txt','md','json','csv'].includes(((file.filename || '').split('.').pop() || '').toLowerCase())) {
        const pre = document.createElement('pre');
        pre.textContent = await blob.text();
        body.appendChild(pre);
      } else {
        body.innerHTML = '<div class="workspace-empty">该文件暂不支持内嵌预览，请下载后查看。</div>';
      }
      if (status) status.textContent = '文件预览 · 已完成';
      const closeModal = () => { URL.revokeObjectURL(objectUrl); backdrop.remove(); };
      close.addEventListener('click', closeModal);
      backdrop.addEventListener('click', event => { if (event.target === backdrop) closeModal(); });
      download.addEventListener('click', () => downloadFile(file, source, pct => { download.textContent = '下载中 ' + pct + '%'; }));
    } catch (error) {
      console.error(error);
      alert('文件预览失败');
    }
  }
  async function downloadFile(file, source = 'library', onProgress = null) {
    try {
      await ensureToken();
      const base = source === 'library' ? '/library/files/' : '/files/';
      const url = API + base + file.id + '/download';
      const result = await downloadWithProgress(url, onProgress);
      const objectUrl = URL.createObjectURL(result.blob);
      const anchor = document.createElement('a');
      anchor.href = objectUrl;
      anchor.download = file.filename || file.name || 'download';
      anchor.click();
      setTimeout(() => URL.revokeObjectURL(objectUrl), 10000);
    } catch (error) {
      console.error(error);
      alert('文件下载失败');
    }
  }
  function previewLibraryFile(file) { return openFilePreview(file, 'library'); }
  function downloadLibraryFile(file) { return downloadFile(file, 'library'); }
    async function uploadLibraryFiles(files) {
    if (!files.length) return;
    const list = $('#libraryFileList');
    try {
      await ensureToken();
      for (const file of files) {
        const form = new FormData();
        form.append('file', file);
        const row = document.createElement('div');
        row.className = 'file-row';
        row.innerHTML = '<div class="file-icon">UP</div><div style="min-width:0;flex:1"><div class="file-name">' + escapeHtml(file.name) + '</div><div class="file-meta">上传中 0%</div></div>';
        list.appendChild(row);
        const meta = row.querySelector('.file-meta');
        const res = await uploadWithProgress(API + '/library/upload', form, pct => {
          meta.textContent = '上传中 ' + pct + '%';
        });
        row.remove();
        if (res.status < 200 || res.status >= 300) throw new Error('上传失败');
      }
      loadLibraryFiles();
    } catch (error) {
      console.error(error);
      alert('资料库上传失败，请稍后重试');
    }
  }
    function renderWorkspace() {
    const list = $('#workspaceProjectList');
    const count = $('#workspaceProjectCount');
    const detail = $('#workspaceProjectDetail');
    if (!list || !detail) return;
    const projects = [...state.projects].sort((a, b) => Number(b.pinned) - Number(a.pinned) || b.updatedAt - a.updatedAt);
    if (count) count.textContent = projects.length + ' 个项目';
    list.innerHTML = '';
    detail.innerHTML = '';
    if (!projects.length) {
      const empty = document.createElement('div');
      empty.className = 'workspace-empty';
      empty.textContent = '还没有项目。请在工作次侧栏中新建项目。';
      list.appendChild(empty);
      detail.style.display = 'none';
      return;
    }
    detail.style.display = 'block';
    let selected = projects.find(project => project.id === state.activeWorkspaceProject) || projects[0];
    state.activeWorkspaceProject = selected.id;
    projects.forEach(project => {
      const row = document.createElement('div');
      row.className = 'workspace-project-row' + (project.id === selected.id ? ' active' : '');
      const icon = document.createElement('div');
      icon.className = 'workspace-project-icon';
      icon.textContent = '项';
      const info = document.createElement('div');
      info.className = 'workspace-project-info';
      const title = document.createElement('div');
      title.className = 'workspace-project-title';
      title.textContent = (project.pinned ? '📌 ' : '') + project.title;
      const meta = document.createElement('div');
      meta.className = 'workspace-project-meta';
      const convCount = state.conversations.filter(conv => conv.mode === 'work' && conv.projectId === project.id).length;
      meta.textContent = convCount + ' 个对话 · ' + formatTime(project.updatedAt);
      info.appendChild(title);
      info.appendChild(meta);
      const view = document.createElement('button');
      view.className = 'workspace-project-open';
      view.textContent = '详情';
      view.addEventListener('click', () => {
        state.activeWorkspaceProject = project.id;
        renderWorkspace();
        detail.scrollIntoView({ block: 'nearest', behavior: 'smooth' });
      });
      row.appendChild(icon);
      row.appendChild(info);
      row.appendChild(view);
      list.appendChild(row);
    });
    const conversations = state.conversations
      .filter(conv => conv.mode === 'work' && conv.projectId === selected.id)
      .sort((a, b) => Number(b.pinned) - Number(a.pinned) || b.updatedAt - a.updatedAt);
    const projectFiles = selected.files || [];
    const generatedFiles = selected.conversationFiles || [];
    const head = document.createElement('div');
    head.className = 'workspace-detail-head';
    head.innerHTML = '<div><div class="workspace-detail-title">' + escapeHtml((selected.pinned ? '📌 ' : '') + selected.title) + '</div><div class="workspace-detail-sub">项目文件与相关数据 · 更新于 ' + formatTime(selected.updatedAt) + '</div></div><span class="workspace-detail-badge">项目数据</span>';
    const grid = document.createElement('div');
    grid.className = 'workspace-detail-grid';
    grid.innerHTML = '<div class="workspace-detail-stat"><strong>' + conversations.length + '</strong><span>关联对话</span></div><div class="workspace-detail-stat"><strong>' + projectFiles.length + '</strong><span>项目文件</span></div>';
    const files = document.createElement('div');
    files.className = 'workspace-detail-section';
    const filesHead = document.createElement('div');
    filesHead.className = 'workspace-detail-section-head';
    filesHead.innerHTML = '<h4>项目文件</h4>';
    const addFile = document.createElement('button');
    addFile.className = 'workspace-add-file';
    addFile.textContent = '添加文件';
    const fileInput = document.createElement('input');
    fileInput.type = 'file';
    fileInput.multiple = true;
    fileInput.style.display = 'none';
    addFile.addEventListener('click', () => fileInput.click());
    fileInput.addEventListener('change', async () => {
      if (!selected.files) selected.files = [];
      const chosen = [...fileInput.files];
      if (!chosen.length) return;
      addFile.disabled = true;
      addFile.textContent = '上传中…';
      try {
        await ensureToken();
        for (const file of chosen) {
          const form = new FormData();
          form.append('file', file);
          const res = await uploadWithProgress(API + '/files/upload', form, pct => {
            addFile.textContent = '上传中 ' + pct + '%';
          });
          if (res.status < 200 || res.status >= 300) throw new Error('上传失败');
          const data = res.data;
          selected.files.push({
            id: data.id, name: data.filename || file.name, size: data.size ?? file.size,
            type: data.content_type || file.type || '未知类型', addedAt: Date.parse(data.created_at) || now()
          });
        }
        selected.updatedAt = now();
        saveProjects();
        renderWorkspace();
      } catch (error) {
        console.error(error);
        alert('项目文件上传失败，请稍后重试');
      } finally {
        addFile.disabled = false;
        addFile.textContent = '添加文件';
      }
    });
    filesHead.appendChild(addFile);
    files.appendChild(filesHead);
    files.appendChild(fileInput);
    if (!projectFiles.length) {
      const empty = document.createElement('div');
      empty.className = 'workspace-detail-empty';
      empty.textContent = '当前项目暂无文件。可添加本地文件，用于项目内工作引用。';
      files.appendChild(empty);
    } else {
      projectFiles.forEach(file => {
        const row = document.createElement('div');
        row.className = 'workspace-file-row';
        const type = document.createElement('div');
        type.className = 'workspace-file-type';
        type.textContent = (file.name.split('.').pop() || 'FILE').slice(0, 4).toUpperCase();
        const info = document.createElement('div');
        info.style.minWidth = '0';
        info.style.flex = '1';
        const name = document.createElement('div');
        name.className = 'workspace-file-name';
        name.textContent = file.name;
        const meta = document.createElement('div');
        meta.className = 'workspace-file-meta';
        meta.textContent = formatBytes(file.size) + ' · ' + formatTime(file.addedAt);
        info.appendChild(name);
        info.appendChild(meta);
        const actions = document.createElement('div');
        actions.className = 'file-actions';
        const preview = document.createElement('button');
        preview.className = 'text-btn';
        preview.textContent = '预览';
        preview.addEventListener('click', () => openFilePreview({ ...file, filename: file.name }, 'files'));
        const download = document.createElement('button');
        download.className = 'text-btn';
        download.textContent = '下载';
        download.addEventListener('click', () => downloadFile({ ...file, filename: file.name }, 'files'));
        const remove = document.createElement('button');
        remove.className = 'text-btn';
        remove.textContent = '移除';
        remove.addEventListener('click', () => {
          selected.files = (selected.files || []).filter(item => item.id !== file.id);
          saveProjects();
          renderWorkspace();
        });
        actions.appendChild(preview);
        actions.appendChild(download);
        actions.appendChild(remove);
        row.appendChild(type);
        row.appendChild(info);
        row.appendChild(actions);
        files.appendChild(row);
      });
    }
    const data = document.createElement('div');
    data.className = 'workspace-detail-section';
    const dataHead = document.createElement('div');
    dataHead.className = 'workspace-detail-section-head';
    dataHead.innerHTML = '<h4>对话数据</h4>';
    data.appendChild(dataHead);
    if (!generatedFiles.length) {
      const empty = document.createElement('div');
      empty.className = 'workspace-detail-empty';
      empty.textContent = '对话产生的文件会保存在这里。当前暂无对话文件。';
      data.appendChild(empty);
    } else {
      generatedFiles.forEach(file => {
        const row = document.createElement('div');
        row.className = 'workspace-file-row';
        const type = document.createElement('div');
        type.className = 'workspace-file-type';
        type.textContent = 'OUT';
        const name = document.createElement('div');
        name.className = 'workspace-file-name';
        name.textContent = file.name;
        row.appendChild(type);
        row.appendChild(name);
        data.appendChild(row);
      });
    }
    detail.appendChild(head);
    detail.appendChild(grid);
    detail.appendChild(files);
    detail.appendChild(data);
  }
    function renderProjects() {
    renderWorkspace();
    const isWork = state.currentView === 'work';
    ui.projectSection.classList.toggle('hidden', !isWork);
    if (!isWork) return;
    if (ui.toggleProjectsAll) ui.toggleProjectsAll.setAttribute('aria-expanded', String(!state.projectsCollapsed));
    ui.projectList.classList.toggle('hidden', state.projectsCollapsed);
    ui.projectList.innerHTML = '';
    const projects = [...state.projects].sort((a, b) => Number(b.pinned) - Number(a.pinned) || b.updatedAt - a.updatedAt);
    if (!projects.length) {
      const empty = document.createElement('div');
      empty.className = 'project-empty';
      empty.textContent = '还没有项目';
      ui.projectList.appendChild(empty);
      return;
    }
    projects.forEach(project => {
      const row = document.createElement('div');
      row.className = 'project-row' + (state.activeProject === project.id ? ' active' : '') + (project.collapsed ? ' project-collapsed' : '');
      const toggle = document.createElement('button');
      toggle.className = 'project-toggle';
      toggle.title = project.collapsed ? '展开项目对话' : '收起项目对话';
      toggle.innerHTML = '<svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="m6 9 6 6 6-6"/></svg>';
      toggle.addEventListener('click', event => {
        event.stopPropagation();
        project.collapsed = !project.collapsed;
        saveProjects();
        renderProjects();
      });
      const main = document.createElement('button');
      main.className = 'project-main';
      main.title = project.title;
      main.textContent = (project.pinned ? '📌 ' : '') + project.title;
      main.addEventListener('click', () => {
        state.activeProject = project.id;
        renderProjects();
      });
      const add = document.createElement('button');
      add.className = 'project-add';
      add.title = '在项目下新建对话';
      add.textContent = '＋';
      add.addEventListener('click', event => {
        event.stopPropagation();
        startNewConversation('work', project.id);
      });
      const menuBtn = document.createElement('button');
      menuBtn.className = 'project-menu-btn';
      menuBtn.title = '项目设置';
      menuBtn.textContent = '•••';
      const menu = document.createElement('div');
      menu.className = 'project-menu';
      menu.innerHTML = '<button data-project-action="rename">编辑名称</button><button data-project-action="pin">' + (project.pinned ? '取消置顶' : '置顶') + '</button><button data-project-action="delete">删除</button>';
      menuBtn.addEventListener('click', event => {
        event.stopPropagation();
        closeMenus();
        menu.classList.add('open');
      });
      menu.addEventListener('click', async event => {
        const action = event.target.dataset.projectAction;
        if (!action) return;
        try {
          await ensureToken();
          if (action === 'rename') {
            const value = prompt('编辑项目名称', project.title);
            if (value !== null && value.trim()) {
              const res = await fetch(API + '/projects/' + project.id, {
                method: 'PATCH',
                headers: { Authorization: 'Bearer ' + state.token, 'Content-Type': 'application/json' },
                body: JSON.stringify({ name: value.trim() })
              });
              if (!res.ok) throw new Error('重命名失败');
              project.title = value.trim();
              project.updatedAt = now();
              saveProjects();
            }
          }
          if (action === 'pin') {
            const nextPinned = !project.pinned;
            const res = await fetch(API + '/projects/' + project.id, {
              method: 'PATCH',
              headers: { Authorization: 'Bearer ' + state.token, 'Content-Type': 'application/json' },
              body: JSON.stringify({ pinned: nextPinned })
            });
            if (!res.ok) throw new Error('置顶失败');
            project.pinned = nextPinned;
            saveProjects();
          }
          if (action === 'delete' && confirm('确定删除这个项目吗？项目下的对话会移到普通对话中。')) {
            const res = await fetch(API + '/projects/' + project.id, {
              method: 'DELETE',
              headers: { Authorization: 'Bearer ' + state.token }
            });
            if (!res.ok) throw new Error('删除失败');
            state.projects = state.projects.filter(item => item.id !== project.id);
            state.conversations.forEach(conv => { if (conv.projectId === project.id) conv.projectId = null; });
            if (state.activeProject === project.id) state.activeProject = null;
            saveProjects();
            saveState();
            renderHistory('work');
          }
        } catch (error) {
          console.error(error);
          alert('项目操作失败，请稍后重试');
        }
        closeMenus();
        renderProjects();
      });
      row.appendChild(toggle);
      row.appendChild(main);
      row.appendChild(add);
      row.appendChild(menuBtn);
      row.appendChild(menu);
      ui.projectList.appendChild(row);
      const conversations = state.conversations
        .filter(conv => conv.mode === 'work' && conv.projectId === project.id && (conv.messages.length > 0 || (conv.serverMessageCount || 0) > 0 || conv.id === state.active.work))
        .sort((a, b) => Number(b.pinned) - Number(a.pinned) || b.updatedAt - a.updatedAt);
      const tree = document.createElement('div');
      tree.className = 'project-conversations';
      if (!conversations.length) {
        const empty = document.createElement('div');
        empty.className = 'project-empty';
        empty.textContent = '暂无对话';
        tree.appendChild(empty);
      } else {
        conversations.forEach(conv => tree.appendChild(createSidebarConversationRow(conv, 'work', 'project-conversation-row', 'project-conversation-main', 'conversation-side-menu-btn')));
      }
      ui.projectList.appendChild(tree);
    });
  }
    function activeConversation(mode) {
    const id = state.active[mode];
    return state.conversations.find(item => item.id === id) || null;
  }
  function truncate(text, length = 28) {
    return text.length > length ? text.slice(0, length) + '…' : text;
  }
  function escapeHtml(text) {
    return String(text).replace(/[&<>"']/g, c => ({ '&':'&amp;', '<':'&lt;', '>':'&gt;', '"':'&quot;', "'":'&#39;' }[c]));
  }
  function renderText(text) {
    return escapeHtml(text).replace(/\*\*(.+?)\*\*/g, '<strong>$1</strong>').replace(/\n/g, '<br>');
  }
  function stripProtocolMarkers(content) {
    let text = content || '';
    while (true) {
      const updated = text.replace(/^\[\[(?:FILES:[^\]]+|TOOL:(?:search|homework))\]\]\n?/, '');
      if (updated === text) return text;
      text = updated;
    }
  }
  function setWorkTool(tool) {
    state.workTool = tool || null;
    const chip = $('#workFeature');
    if (chip) {
      const labels = { search: '标准检索', homework: '习题解答' };
      chip.textContent = tool && labels[tool] ? '当前功能：' + labels[tool] + ' ×' : '未选择功能';
      chip.title = tool ? '点击退出当前功能，恢复通用工作模式' : '';
      chip.style.cursor = tool ? 'pointer' : '';
    }
    if (!tool && modes.work && modes.work.input) {
      const v = modes.work.input.value;
      if (v === '请帮我检索相关标准：' || v === '请帮我解答这道题：') modes.work.input.value = '';
    }
  }
  function protocolCitationPage(source) {
    const page = source && source.pdf_page_start;
    return source && source.citation_location !== 'document' && Number.isInteger(page) && page > 0 ? page : null;
  }
  function protocolCitationLabel(source) {
    const page = protocolCitationPage(source);
    if (page === null) return '同版本 PDF';
    const formatted = 'PDF 第 ' + page + ' 页';
    if (source.citation_location === 'clause') return '条款起始页（' + formatted + '）';
    if (source.citation_location === 'figure') return '图示所在页（' + formatted + '）';
    return formatted;
  }
  function protocolCitationHref(source) {
    if (!source || !source.spec || !source.version || !source.url) return null;
    const spec = /^3GPP TS (\d{2})\.(\d{3})$/.exec(source.spec);
    const version = /^(\d{1,2})\.(\d{1,2})\.(\d{1,2})$/.exec(source.version);
    if (!spec || !version || Number(version[1]) !== Number(source.release)) return null;
    try {
      const url = new URL(source.url);
      const number = '1' + spec[1] + spec[2];
      const series = number.slice(0, 4);
      const parts = version.slice(1).map(part => part.padStart(2, '0'));
      const pattern = new RegExp('^/deliver/etsi_ts/' + series + '00_' + series + '99/' + number + '/' + parts.join('\\.') + '_\\d+/ts_' + number + 'v' + parts.join('') + 'p\\.pdf$');
      if (url.origin !== 'https://www.etsi.org' || url.username || url.password || url.search || url.hash || !pattern.test(url.pathname)) return null;
      const page = protocolCitationPage(source);
      if (page !== null) url.hash = 'page=' + page;
      return url.href;
    } catch (_) {
      return null;
    }
  }
  function renderProtocolCitations(container, citations) {
    if (!container) return;
    container.innerHTML = '';
    if (!Array.isArray(citations) || !citations.length) {
      container.style.display = 'none';
      return;
    }
    container.style.display = '';
    const title = document.createElement('div');
    title.style.fontWeight = '600';
    title.textContent = '原文引用：';
    container.appendChild(title);
    citations.forEach(source => {
      const item = document.createElement('div');
      const parts = [source.marker ? '[' + source.marker + ']' : '', source.spec || '', source.version ? 'v' + source.version : '', source.clause ? 'Clause ' + source.clause : ''].filter(Boolean);
      const prefix = document.createElement('span');
      prefix.textContent = parts.join(' ') + ' · ';
      item.appendChild(prefix);
      const href = protocolCitationHref(source);
      if (href) {
        const link = document.createElement('a');
        link.href = href;
        link.target = '_blank';
        link.rel = 'noopener noreferrer';
        link.className = 'protocol-pdf-link';
        link.textContent = protocolCitationLabel(source);
        item.appendChild(link);
      } else {
        const plain = document.createElement('span');
        plain.textContent = protocolCitationLabel(source);
        item.appendChild(plain);
      }
      container.appendChild(item);
    });
  }
  function protocolErrorText(item) {
    if (!item) return '标准检索失败，请稍后重试。';
    if (item.error_detail) return item.error_detail;
    if (item.error_kind === 'scope_unavailable') return '未在当前协议库中找到所请求的 3GPP 规范或版本范围。';
    if (item.error_kind === 'billing') return '检索或重排服务余额不足，请检查 DashScope 计费状态。';
    if (item.error_kind === 'credential') return '自定义模型缺少可用 API Key，请重新配置后重试。';
    if (item.status === 'canceled') return '已取消本次标准检索。';
    if (item.status === 'generation_interrupted') return '回答生成中断，请稍后重试。';
    return '标准检索失败，请稍后重试。';
  }
  function formatBytes(bytes) {
    if (!Number.isFinite(bytes) || bytes <= 0) return '0 B';
    const units = ['B', 'KB', 'MB', 'GB'];
    const index = Math.min(Math.floor(Math.log(bytes) / Math.log(1024)), units.length - 1);
    return (bytes / Math.pow(1024, index)).toFixed(index ? 1 : 0) + ' ' + units[index];
  }
    function formatTime(timestamp) {
    if (!timestamp) return '';
    const date = new Date(timestamp);
    const today = new Date();
    const hm = date.toLocaleTimeString('zh-CN', { hour: '2-digit', minute: '2-digit', hour12: false });
    return date.toDateString() === today.toDateString() ? hm : (date.getMonth() + 1) + '/' + date.getDate() + ' ' + hm;
  }
  function appendMessage(container, message, options = {}) {
    const row = document.createElement('div');
    row.className = 'message ' + message.role;
    const avatar = document.createElement('div');
    avatar.className = 'message-avatar';
    avatar.textContent = message.role === 'user' ? '你' : 'W';
    const content = document.createElement('div');
    content.className = 'message-content';
    let status = null;
    if (message.role === 'assistant' && options.statusText) {
      status = document.createElement('div');
      status.className = 'message-status';
      status.textContent = options.statusText;
      content.appendChild(status);
    }
    const bubble = document.createElement('div');
    bubble.className = 'message-bubble';
    if (message.role === 'assistant' && options.thinking) bubble.classList.add('thinking');
    const bodyEl = document.createElement('div');
    bodyEl.innerHTML = renderText(message.content || '');
    bubble.appendChild(bodyEl);
    const citationsEl = document.createElement('div');
    citationsEl.className = 'protocol-citations';
    renderProtocolCitations(citationsEl, message.citations || []);
    bubble.appendChild(citationsEl);
    content.appendChild(bubble);
    const time = document.createElement('div');
    time.className = 'message-time';
    time.textContent = formatTime(message.time);
    content.appendChild(time);
    row.appendChild(avatar);
    row.appendChild(content);
    container.appendChild(row);
    container.classList.add('has-messages');
    return {
      row, bubble, body: bodyEl, citationsEl, status, time,
      setCitations: list => renderProtocolCitations(citationsEl, list)
    };
  }
  function renderMode(mode) {
    const cfg = modes[mode];
    const conv = activeConversation(mode);
    cfg.title.textContent = conv ? conv.title : '新对话';
    cfg.menuBtn.disabled = !conv;
    cfg.messages.innerHTML = '';
    if (conv && conv.messages.length) {
      cfg.view.classList.add('chatting');
      conv.messages.forEach(message => appendMessage(cfg.messages, message));
      cfg.messages.classList.add('has-messages');
    } else {
      cfg.view.classList.remove('chatting');
      cfg.messages.classList.remove('has-messages');
    }
    updateMenuLabel(mode);
  }
  function createSidebarConversationRow(conv, mode, rowClass, mainClass, menuClass) {
    const row = document.createElement('div');
    row.className = rowClass + (conv.id === state.active[mode] ? ' active' : '');
    const main = document.createElement('button');
    main.className = mainClass;
    main.title = conv.title;
    if (rowClass === 'history-row') {
      const title = document.createElement('span');
      title.className = 'history-title';
      title.textContent = (conv.pinned ? '📌 ' : '') + conv.title;
      const meta = document.createElement('span');
      meta.className = 'history-meta';
      meta.textContent = formatTime(conv.updatedAt);
      main.appendChild(title);
      main.appendChild(meta);
    } else {
      main.textContent = (conv.pinned ? '📌 ' : '') + conv.title;
    }
    main.addEventListener('click', () => {
      state.active[mode] = conv.id;
      saveState();
      show(mode);
    });
    const menuBtn = document.createElement('button');
    menuBtn.className = menuClass;
    menuBtn.title = '对话设置';
    menuBtn.textContent = '•••';
    const menu = document.createElement('div');
    menu.className = 'project-menu';
    menu.innerHTML = '<button data-conversation-action="rename">编辑对话</button><button data-conversation-action="pin">' + (conv.pinned ? '取消置顶' : '置顶') + '</button><button data-conversation-action="delete">删除</button>';
    menuBtn.addEventListener('click', event => {
      event.stopPropagation();
      closeMenus();
      menu.classList.add('open');
    });
    menu.addEventListener('click', event => {
      const action = event.target.dataset.conversationAction;
      if (!action) return;
      if (action === 'rename') {
        const value = prompt('编辑对话名称', conv.title);
        if (value !== null && value.trim()) {
          conv.title = value.trim();
          conv.updatedAt = now();
          saveState();
        }
      }
      if (action === 'pin') {
        conv.pinned = !conv.pinned;
        saveState();
      }
      if (action === 'delete' && confirm('确定删除这个对话吗？')) {
        state.conversations = state.conversations.filter(item => item.id !== conv.id);
        if (state.active[mode] === conv.id) state.active[mode] = null;
        saveState();
        if (conv.sessionId && state.token) {
          fetch(API + '/sessions/' + conv.sessionId, { method: 'DELETE', headers: { Authorization: 'Bearer ' + state.token } }).catch(async () => {});
        }
      }
      closeMenus();
      renderMode(mode);
      renderHistory(mode);
      renderProjects();
    });
    row.appendChild(main);
    row.appendChild(menuBtn);
    row.appendChild(menu);
    return row;
  }
  function renderHistory(mode) {
    if (ui.secondaryTitle) ui.secondaryTitle.textContent = mode === 'chat' ? '对话' : '工作';
    if (ui.secondarySub) ui.secondarySub.textContent = mode === 'chat' ? '对话记录' : '工作记录';
    if (ui.historyLabel) ui.historyLabel.textContent = '对话';
    if (ui.toggleHistoryAll) ui.toggleHistoryAll.setAttribute('aria-expanded', String(!state.historyCollapsed));
    if (ui.history) ui.history.classList.toggle('hidden', state.historyCollapsed);
    const list = ui.history;
    if (!list) return;
    list.innerHTML = '';
    const items = state.conversations
      .filter(item => item.mode === mode && (mode === 'chat' || !item.projectId) && (item.messages.length > 0 || (item.serverMessageCount || 0) > 0 || item.id === state.active[mode]))
      .sort((a, b) => Number(b.pinned) - Number(a.pinned) || b.updatedAt - a.updatedAt);
    if (!items.length) {
      const empty = document.createElement('div');
      empty.className = 'history-empty';
      empty.textContent = '还没有对话';
      list.appendChild(empty);
      return;
    }
    items.forEach(conv => list.appendChild(createSidebarConversationRow(conv, mode, 'history-row', 'history-entry', 'history-menu-btn')));
  }
    function updateMenuLabel(mode) {
    const conv = activeConversation(mode);
    const pin = modes[mode].menu.querySelector('[data-action="pin"]');
    if (pin) pin.textContent = conv && conv.pinned ? '取消置顶' : '置顶';
  }
  function requireLogin(mode, text) {
    if (!interrupted) {
      interrupted = {
        userId: state.user.user_id || tokenPayload().sub,
        active: { ...state.active }, mode: mode || state.secondaryMode, text: text || ''
      };
    }
    state.conversations = [];
    state.projects = [];
    state.active = { chat: null, work: null };
    state.attachments = { chat: [], work: [] };
    for (const key of ['chat', 'work']) {
      modes[key].input.value = '';
      renderMode(key);
    }
    state.user = { display_name: '游客', email: '' };
    updateProfileUI();
    show('login');
    loginError.textContent = '登录已过期，请重新登录原账号以继续之前的对话。';
    loginError.style.display = 'block';
    throw new Error(loginError.textContent);
  }

  async function ensureToken() {
    if (interrupted) return requireLogin();
    if (state.token) return state.token;
    const res = await fetch(API + '/auth/guest', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: '{}' });
    if (!res.ok) throw new Error('游客登录失败');
    const data = await res.json();
    state.token = data.access_token;
    saveToken(state.token, false);
    state.isGuest = true;
    return state.token;
  }
  function tokenPayload() {
    try {
      const payload = state.token.split('.')[1].replace(/-/g, '+').replace(/_/g, '/');
      return JSON.parse(atob(payload));
    } catch (_) { return {}; }
  }
  function tokenEmail() { return interrupted ? '' : tokenPayload().email || ''; }
  function updateProfileUI() {
    let link = $('#usageLink');
    if (state.user.can_view_usage && !link) {
      link = document.createElement('a');
      link.id = 'usageLink';
      link.href = '/assets/admin.html#workspace';
      link.target = '_blank';
      link.rel = 'noopener';
      link.className = 'secondary-btn';
      link.style.cssText = 'display:inline-flex;margin:12px 0;text-decoration:none';
      link.textContent = '管理员监控后台 →';
      $('#profileAccountHint')?.parentElement?.after(link);
    } else if (!state.user.can_view_usage) link?.remove();
    const name = state.user.display_name || '游客';
    const initial = name.trim().slice(0, 1) || '游';
    ['profileAvatar', 'settingsAvatar'].forEach(id => { const el = document.getElementById(id); if (el) el.textContent = initial; });
    ['profileName', 'settingsDisplayName'].forEach(id => { const el = document.getElementById(id); if (el) el.textContent = name; });
    const email = state.user.email || tokenEmail() || '';
    if ($('#settingsEmail')) $('#settingsEmail').textContent = email || '未登录';
    if ($('#profileNameInput')) $('#profileNameInput').value = name;
    if ($('#profileAccountHint')) $('#profileAccountHint').textContent = state.isGuest ? '当前为游客模式，登录后可保存数据。' : '当前账号信息可在此修改。';
    $$('.profile-avatar').forEach(el => { el.style.background = state.avatarColor; });
    $$('.avatar-color').forEach(btn => btn.classList.toggle('active', btn.dataset.avatarColor === state.avatarColor));
  }
  function updateAuthNav() {
    const navItem = document.querySelector('[data-nav="login"]');
    if (navItem) {
      navItem.title = state.isGuest ? '去登录' : '切换账号';
      const navLabel = navItem.querySelector('.nav-label');
      if (navLabel) navLabel.textContent = state.isGuest ? '去登录' : '切换账号';
    }
    const settingsLogin = document.querySelector('#profileLoginAction') || document.querySelector('#view-settings [data-nav="login"]');
    if (settingsLogin) settingsLogin.textContent = state.isGuest ? '去登录' : '切换账号';
    updateProfileUI();
  }
  async function loadUserProfile() {
    if (!state.token) {
      state.user = { display_name: '游客', email: '' };
      updateProfileUI();
      return;
    }
    const token = state.token;
    const res = await fetch(API + '/auth/me', { headers: { Authorization: 'Bearer ' + token } });
    if (token !== state.token) return;
    if (res.status === 401 || res.status === 404) return requireLogin();
    if (!res.ok) throw new Error('暂时无法获取账号信息，请刷新重试');
    const data = await res.json();
    state.isGuest = data.is_guest ?? state.isGuest;
    state.user = { ...data, display_name: data.display_name || '用户', email: data.email || tokenEmail() };
    saveUserRecord(state.user);
    heartbeat();
    updateProfileUI();
  }
  async function loadProjectsFromServer() {
    await ensureToken();
    const token = state.token;
    const res = await fetch(API + '/projects/', { headers: { Authorization: 'Bearer ' + token } });
    if (token !== state.token) return;
    if (res.status === 401) return requireLogin();
    if (!res.ok) return;
    const rows = await res.json();
    const saved = loadJSON(PROJECT_KEY, []);
    const previous = new Map((Array.isArray(saved) ? saved : []).map(item => [item.id, item]));
    state.projects = rows.map(row => {
      const old = previous.get(row.id) || {};
      return {
        id: row.id,
        title: row.name || '未命名项目',
        pinned: Boolean(row.pinned),
        createdAt: Date.parse(row.created_at) || now(),
        updatedAt: Date.parse(row.updated_at) || now(),
        files: old.files || [],
        conversationFiles: old.conversationFiles || [],
        collapsed: Boolean(old.collapsed)
      };
    });
    saveProjects();
    renderProjects();
    renderWorkspace();
  }
  const loadingHistory = new WeakMap();
  async function loadConversationMessages(conv) {
    if (conv.messagesLoaded || !conv.sessionId || !conv.serverMessageCount) return true;
    if (loadingHistory.has(conv)) return loadingHistory.get(conv);
    const token = state.token;
    const load = async () => {
      const res = await fetch(API + '/sessions/' + conv.sessionId + '/messages', {
        headers: { Authorization: 'Bearer ' + token }
      });
      if (token !== state.token) return false;
      if (res.status === 401) return requireLogin(conv.mode, modes[conv.mode].input.value);
      if (!res.ok) throw new Error('无法读取原会话');
      const rows = await res.json();
      if (!rows.length || token !== state.token) throw new Error('未读到历史消息');
      conv.messages = rows.map(item => ({
        role: item.role, content: stripProtocolMarkers(item.content),
        citations: Array.isArray(item.citations) ? item.citations : [],
        time: Date.parse(item.created_at) || now()
      }));
      conv.serverMessageCount = rows.length;
      conv.messagesLoaded = true;
      saveState();
      return true;
    };
    const promise = load().catch(() => {
      if (!interrupted && token === state.token && activeConversation(conv.mode) === conv) {
        alert('历史消息暂时无法读取。请确认当前账号，重新打开原会话再试。');
      }
      return false;
    }).finally(() => loadingHistory.delete(conv));
    loadingHistory.set(conv, promise);
    return promise;
  }
  async function loadSessionsFromServer() {
    await ensureToken();
    const token = state.token;
    const res = await fetch(API + '/sessions/', { headers: { Authorization: 'Bearer ' + token } });
    if (token !== state.token) return;
    if (res.status === 401) return requireLogin();
    if (!res.ok) throw new Error('历史列表加载失败，请刷新重试');
    const rows = await res.json();
    const cached = loadJSON(CONV_KEY, null) || loadJSON(LEGACY_CONV_KEY, []);
    const byId = new Map((Array.isArray(cached) ? cached : []).map(conv => [conv.id, conv]));
    // Only IDs returned for the authenticated owner may appear. Reload messages on open.
    state.conversations = rows.map(row => {
      const old = byId.get(row.id);
      const mode = row.project_id ? 'work' : row.mode || state.sessionModes[row.id] || old?.mode || 'chat';
      state.sessionModes[row.id] = mode;
      return {
        id: row.id, sessionId: row.id, mode,
        projectId: row.project_id || null, title: row.title || '未命名对话',
        pinned: Boolean(old?.pinned), createdAt: Date.parse(row.created_at) || now(),
        updatedAt: Date.parse(row.updated_at) || now(), messages: [],
        messagesLoaded: false, serverMessageCount: row.message_count || 0
      };
    });
    for (const mode of ['chat', 'work']) {
      if (activeConversation(mode)?.mode !== mode) state.active[mode] = null;
    }
    localStorage.setItem(SESSION_MODES_KEY, JSON.stringify(state.sessionModes));
    saveState();
    renderHistory(state.currentView === 'work' ? 'work' : 'chat');
    renderProjects();
  }
  async function createServerSession(projectId, title, mode, draft) {
    await ensureToken();
    const params = new URLSearchParams();
    if (projectId) params.set('project_id', projectId);
    params.set('mode', mode);
    if (title) params.set('title', title);
    const url = API + '/sessions/' + (params.toString() ? '?' + params.toString() : '');
    const res = await fetch(url, { method: 'POST', headers: { Authorization: 'Bearer ' + state.token, 'Content-Type': 'application/json' }, body: '{}' });
    if (res.status === 401) return requireLogin(mode, draft);
    if (!res.ok) throw new Error('创建会话失败');
    return (await res.json()).id;
  }
  async function ensureConversationSession(conv, draft) {
    if (conv.sessionId) return conv.sessionId;
    const sessionId = await createServerSession(conv.projectId || null, conv.title || '', conv.mode, draft);
    const oldId = conv.id;
    conv.id = sessionId;
    conv.sessionId = sessionId;
    ['chat', 'work'].forEach(mode => { if (state.active[mode] === oldId) state.active[mode] = sessionId; });
    state.sessionModes[sessionId] = conv.mode;
    localStorage.setItem(SESSION_MODES_KEY, JSON.stringify(state.sessionModes));
    saveState();
    return sessionId;
  }
  function setActiveNav(name) {
    $$('.nav-item').forEach(item => {
      const nav = item.dataset.nav;
      const active = nav === name || (name === 'papers' && nav === 'functions') || (name === 'project' && nav === 'workspace');
      item.classList.toggle('active', active);
    });
  }
  function setPrimaryCollapsed(collapsed) {
    document.body.classList.toggle('sidebar-collapsed', collapsed);
    ui.togglePrimary.title = collapsed ? '展开主侧栏' : '收起主侧栏';
    ui.togglePrimary.setAttribute('aria-pressed', String(!collapsed));
  }
  function syncOverlay() {
    const mobileOpen = innerWidth <= 900 && (ui.sidebar.classList.contains('open') || ui.secondary.classList.contains('open'));
    ui.overlay.classList.toggle('open', mobileOpen);
  }
  function setSecondaryOpen(open) {
    const conversationView = state.currentView === 'chat' || state.currentView === 'work';
    if (!conversationView) {
      ui.secondary.classList.add('hidden');
      ui.secondary.classList.remove('collapsed', 'open');
      syncOverlay();
      return;
    }
    ui.secondary.classList.remove('hidden');
    ui.secondary.classList.toggle('collapsed', !open);
    ui.secondary.classList.toggle('open', open && innerWidth <= 900);
    ui.toggleSecondary.title = open ? '收起对话侧栏' : '打开对话侧栏';
    ui.toggleSecondary.setAttribute('aria-pressed', String(open));
    syncOverlay();
  }
  function show(name) {
    if (interrupted && name !== 'login') name = 'login';
    state.currentView = name;
    renderProjects();
    const titles = { chat: '对话', work: '工作', functions: '功能', papers: '论文速递', settings: '设置', appearance: '外观', login: '登录', library: '资料库', workspace: '工作空间', project: '项目' };
    const viewName = name;
    $$('.view').forEach(view => view.classList.toggle('active', view.id === 'view-' + viewName));
    ui.pageTitle.textContent = titles[name] || 'WirelessAgent';
    setActiveNav(name);
    const conversationView = name === 'chat' || name === 'work';
    if (name === 'papers') loadPapers($('#paperSearch')?.value || '');
    if (name === 'api') {
      const config = loadJSON('wa_api_config_v1', {});
      if ($('#apiDisplayName')) $('#apiDisplayName').value = config.display_name || '';
      if ($('#apiModel')) $('#apiModel').value = config.model || '';
      if ($('#apiBaseUrl')) $('#apiBaseUrl').value = config.api_base_url || '';
      if ($('#apiKey')) $('#apiKey').value = config.api_key || '';
    }
    if (name === 'library') loadLibraryFiles();
    if (conversationView) {
      state.secondaryMode = name;
      renderHistory(name);
      renderMode(name);
      const active = activeConversation(name);
      if (active && active.sessionId && !active.messagesLoaded && (active.serverMessageCount || 0) > 0) {
        loadConversationMessages(active).then(ok => {
          if (!ok || activeConversation(name) !== active) return;
          renderMode(name);
          renderHistory(name);
          renderProjects();
        });
      }
      setPrimaryCollapsed(true);
      setSecondaryOpen(true);
    } else {
      setSecondaryOpen(false);
      setPrimaryCollapsed(false);
    }
    ui.sidebar.classList.remove('open');
    syncOverlay();
    $('.main-scroll').scrollTop = 0;
  }
  function startNewConversation(mode, projectId = null) {
    if (mode === 'work') setWorkTool(null);
    show(mode);
    const existing = activeConversation(mode);
    if (existing && !existing.sessionId && existing.messages.length === 0 && (existing.projectId || null) === projectId) {
      modes[mode].input.focus();
      return;
    }
    const conv = {
      id: 'draft-' + crypto.randomUUID(), sessionId: null, mode, title: '新对话',
      projectId: mode === 'work' ? projectId : null,
      pinned: false, createdAt: now(), updatedAt: now(), messages: []
    };
    state.conversations.push(conv);
    state.active[mode] = conv.id;
    if (projectId) {
      const project = state.projects.find(item => item.id === projectId);
      if (project) { project.collapsed = false; saveProjects(); }
    }
    saveState();
    renderMode(mode);
    renderHistory(mode);
    renderProjects();
    modes[mode].input.focus();
  }
  function closeMenus() {
    Object.values(modes).forEach(cfg => cfg.menu.classList.remove('open'));
    $$('.project-menu').forEach(menu => menu.classList.remove('open'));
  }
  function openConversationSettings(mode) {
    const conv = activeConversation(mode);
    if (!conv) return;
    const backdrop = document.createElement('div');
    backdrop.className = 'modal-backdrop open';
    const modal = document.createElement('div');
    modal.className = 'modal';
    modal.style.width = 'min(380px, 100%)';
    const head = document.createElement('div');
    head.className = 'modal-head';
    head.innerHTML = '<div><div class="settings-title">对话设置</div><p>' + escapeHtml(conv.title) + '</p></div>';
    const close = document.createElement('button');
    close.className = 'close-btn';
    close.textContent = '×';
    head.appendChild(close);
    const actions = document.createElement('div');
    actions.className = 'settings-nav';
    actions.style.marginTop = '16px';
    const edit = document.createElement('button');
    edit.textContent = '编辑对话';
    const pin = document.createElement('button');
    pin.textContent = conv.pinned ? '取消置顶' : '置顶';
    const remove = document.createElement('button');
    remove.textContent = '删除';
    remove.style.color = '#b94b45';
    actions.appendChild(edit);
    actions.appendChild(pin);
    actions.appendChild(remove);
    modal.appendChild(head);
    modal.appendChild(actions);
    backdrop.appendChild(modal);
    document.body.appendChild(backdrop);
    const closeModal = () => backdrop.remove();
    close.addEventListener('click', closeModal);
    backdrop.addEventListener('click', event => { if (event.target === backdrop) closeModal(); });
    edit.addEventListener('click', async () => {
      const value = prompt('编辑对话名称', conv.title);
      if (value !== null && value.trim()) {
        conv.title = value.trim();
        conv.updatedAt = now();
        saveState();
        if (conv.sessionId && state.token) {
          fetch(API + '/sessions/' + conv.sessionId, {
            method: 'PATCH',
            headers: { Authorization: 'Bearer ' + state.token, 'Content-Type': 'application/json' },
            body: JSON.stringify({ title: conv.title })
          }).catch(() => {});
        }
        renderMode(mode);
        renderHistory(mode);
        renderProjects();
      }
      closeModal();
    });
    pin.addEventListener('click', () => {
      conv.pinned = !conv.pinned;
      saveState();
      renderMode(mode);
      renderHistory(mode);
      renderProjects();
      closeModal();
    });
    remove.addEventListener('click', async () => {
      if (!confirm('确定删除这个对话吗？')) return;
      const sessionId = conv.sessionId;
      state.conversations = state.conversations.filter(item => item.id !== conv.id);
      state.active[mode] = null;
      saveState();
      renderMode(mode);
      renderHistory(mode);
      renderProjects();
      if (sessionId && state.token) {
        fetch(API + '/sessions/' + sessionId, { method: 'DELETE', headers: { Authorization: 'Bearer ' + state.token } }).catch(() => {});
      }
      closeModal();
    });
  }
  function setupConversationMenu(mode) {
    const cfg = modes[mode];
    cfg.menuBtn.addEventListener('click', event => {
      event.stopPropagation();
      if (!cfg.menuBtn.disabled) openConversationSettings(mode);
    });
  }
    function renderAttachments(mode) {
    const box = document.getElementById(mode + 'Attachments');
    if (!box) return;
    box.innerHTML = '';
    (state.attachments[mode] || []).forEach(file => {
      const chip = document.createElement('div');
      chip.className = 'attachment-chip';
      const name = document.createElement('span');
      name.textContent = file.name;
      const remove = document.createElement('button');
      remove.type = 'button';
      remove.textContent = '×';
      remove.addEventListener('click', () => {
        state.attachments[mode] = state.attachments[mode].filter(item => item.id !== file.id);
        renderAttachments(mode);
      });
      chip.appendChild(name);
      chip.appendChild(remove);
      box.appendChild(chip);
    });
  }
  async function uploadAttachments(mode, files) {
    if (!files.length) return;
    const box = document.getElementById(mode + 'Attachments');
    try {
      await ensureToken();
      for (const file of files) {
        const form = new FormData();
        form.append('file', file);
        const chip = document.createElement('div');
        chip.className = 'attachment-chip';
        const label = document.createElement('span');
        label.textContent = file.name + ' · 上传中 0%';
        chip.appendChild(label);
        box.appendChild(chip);
        const res = await uploadWithProgress(API + '/files/upload', form, pct => {
          label.textContent = file.name + ' · 上传中 ' + pct + '%';
        });
        chip.remove();
        if (res.status < 200 || res.status >= 300) throw new Error('附件上传失败');
        const data = res.data;
        state.attachments[mode].push({ id: data.id, name: data.filename || file.name, size: data.size ?? file.size, type: data.content_type || file.type });
      }
      renderAttachments(mode);
    } catch (error) {
      console.error(error);
      alert('附件上传失败，请稍后重试');
      renderAttachments(mode);
    }
  }

  function clearAttachments(mode) {
    state.attachments[mode] = [];
    renderAttachments(mode);
  }
    async function sendMessage(mode) {
    const cfg = modes[mode];
    const text = cfg.input.value.trim();
    if (!text || cfg.send.disabled) return;
    if (!activeConversation(mode)) startNewConversation(mode);
    let conv = activeConversation(mode);
    if (!conv) return;
    cfg.send.disabled = true;
    if (!await loadConversationMessages(conv) || activeConversation(mode) !== conv) {
      cfg.send.disabled = false;
      return;
    }
    cfg.input.value = '';
    if (conv.title === '新对话') conv.title = truncate(text, 28);
    const userMessage = { role: 'user', content: text, time: now() };
    conv.messages.push(userMessage);
    conv.updatedAt = userMessage.time;
    saveState();
    cfg.view.classList.add('chatting');
    cfg.messages.classList.add('has-messages');
    appendMessage(cfg.messages, userMessage);
    cfg.title.textContent = conv.title;
    cfg.menuBtn.disabled = false;
    renderHistory(mode);
    renderProjects();
    const live = appendMessage(cfg.messages, { role: 'assistant', content: '正在思考…', time: null }, { statusText: '思考中', thinking: true });
    const startedAt = performance.now();
    let answer = '';
    let pendingForm = null;
    let finished = false;
    const seconds = () => ((performance.now() - startedAt) / 1000).toFixed(1);
    const setStatus = label => { live.status.innerHTML = escapeHtml(label) + ' · <span class="elapsed">' + seconds() + 's</span>'; };
    const timer = setInterval(() => setStatus(answer ? '正在回复' : '思考中'), 100);
    const finish = label => {
      if (finished) return;
      finished = true;
      clearInterval(timer);
      setStatus(label);
      live.time.textContent = formatTime(now());
    };
    const actionWrap = document.createElement('div');
    actionWrap.style.marginTop = '6px';
    actionWrap.style.display = 'none';
    live.bubble.appendChild(actionWrap);
    let protocolRequestId = null;
    let protocolSeq = 0;
    let streamAbort = null;
    let userCanceled = false;
    const clearAction = () => { actionWrap.innerHTML = ''; actionWrap.style.display = 'none'; };
    const showCancelAction = reqId => {
      actionWrap.innerHTML = '';
      actionWrap.style.display = '';
      const btn = document.createElement('button');
      btn.type = 'button';
      btn.textContent = '停止检索';
      btn.style.cssText = 'font-size:12px;padding:3px 10px;border-radius:6px;border:1px solid var(--line);background:var(--surface2);cursor:pointer;';
      btn.addEventListener('click', () => {
        userCanceled = true;
        btn.disabled = true;
        btn.textContent = '正在停止…';
        fetch(API + '/chat/protocol/' + reqId + '/cancel', {
          method: 'POST', headers: { Authorization: 'Bearer ' + state.token }
        }).catch(() => {});
        if (streamAbort) streamAbort.abort();
      });
      actionWrap.appendChild(btn);
    };
    cfg.messages.scrollTop = cfg.messages.scrollHeight;
    try {
      await ensureConversationSession(conv, text);
      const project = conv.projectId ? state.projects.find(item => item.id === conv.projectId) : null;
      const projectFileIds = mode === 'work' && project ? (project.files || []).map(file => file.id).filter(Boolean) : [];
      const attachmentIds = (state.attachments[mode] || []).map(file => file.id).filter(Boolean);
      const fileIds = [...new Set([...projectFileIds, ...attachmentIds])];
      const apiConfig = loadJSON('wa_api_config_v1', {});
      let effectiveTool = mode === 'work' ? state.workTool : null;
      let cleanMessage = text;
      if (mode === 'work' && /^请帮我检索相关标准[:：]\s*/.test(cleanMessage)) {
        effectiveTool = 'search';
        cleanMessage = cleanMessage.replace(/^请帮我检索相关标准[:：]\s*/, '').trim() || text;
      }
      const payload = {
        session_id: conv.sessionId,
        message: cleanMessage,
        mode: mode === 'work' ? 'work' : 'talk',
        tool: effectiveTool,
        file_ids: fileIds,
        model: apiConfig.model || null,
        api_base_url: apiConfig.api_base_url || null,
        api_key: apiConfig.api_key || null
      };
      const consumeStream = async response => {
        const reader = response.body.getReader();
        const decoder = new TextDecoder();
        let buffer = '';
        let localCitations = [];
        let localDone = null;
        const handleLine = line => {
          const trimmed = line.trim();
          if (!trimmed.startsWith('data:')) return;
          const raw = trimmed.slice(5).trim();
          if (!raw) return;
          try {
            const item = JSON.parse(raw);
            if (item.request_id && !protocolRequestId) {
              protocolRequestId = item.request_id;
              showCancelAction(protocolRequestId);
            }
            if (typeof item.seq === 'number') protocolSeq = item.seq;
            if (item.reset) {
              answer = '';
              live.body.innerHTML = '';
            }
            if (item.tool) {
              const phase = item.tool.phase === 'start' ? '正在执行工具：' : '工具完成：';
              setStatus(phase + (item.tool.name || ''));
            }
            if (item.param_form) {
              pendingForm = item.param_form;
            }
            if (item.token) {
              answer += item.token;
              live.bubble.classList.remove('thinking');
              live.body.innerHTML = renderText(answer);
              setStatus('正在回复');
              live.bubble.scrollIntoView({ block: 'end', behavior: 'smooth' });
            }
            if (item.done && Array.isArray(item.citations)) {
              localCitations = item.citations;
              live.setCitations(localCitations);
            }
            if (item.done && item.status) {
              localDone = item;
              if (item.answer && !answer) {
                answer = item.answer;
                live.bubble.classList.remove('thinking');
                live.body.innerHTML = renderText(answer);
              }
            }
            if (item.error) {
              answer += (answer ? '\n\n' : '') + '⚠️ ' + item.error;
              live.bubble.classList.remove('thinking');
              live.body.innerHTML = renderText(answer);
              finish('回复失败');
            }
          } catch (_) {}
        };
        while (true) {
          const { done, value } = await reader.read();
          if (done) break;
          buffer += decoder.decode(value, { stream: true });
          const lines = buffer.split('\n');
          buffer = lines.pop() || '';
          lines.forEach(handleLine);
        }
        buffer += decoder.decode();
        if (buffer.trim()) buffer.split('\n').forEach(handleLine);
        return { citations: localCitations, protocolDone: localDone };
      };
      streamAbort = new AbortController();
      const res = await fetch(API + '/chat/stream', {
        method: 'POST',
        headers: { Authorization: 'Bearer ' + state.token, 'Content-Type': 'application/json' },
        body: JSON.stringify(payload),
        signal: streamAbort.signal
      });
      if (res.status === 401) return requireLogin(mode, text);
      if (res.status === 404) {
        conv.messages = conv.messages.filter(item => item !== userMessage);
        saveState();
        if (activeConversation(mode) === conv) {
          renderMode(mode);
          cfg.input.value = text;
        }
        alert('原对话暂时不可用。请核对账号或稍后重试，系统已保留原会话编号。');
        return;
      }
      if (!res.ok || !res.body) throw new Error('对话接口不可用');
      let { citations, protocolDone } = await consumeStream(res);
      clearAction();
      const applyFinalState = (finalCitations, finalDone) => {
        if (pendingForm) {
          live.bubble.classList.remove('thinking');
          live.body.innerHTML = renderText('请填写参数后开始实验：');
          finish('等待填写参数');
          openParamForm(mode, pendingForm);
          return;
        }
        if (finalDone && finalDone.status !== 'complete') {
          live.bubble.classList.remove('thinking');
          const notice = '⚠️ ' + protocolErrorText(finalDone);
          live.body.innerHTML = renderText(answer ? answer + '\n\n' + notice : notice);
          finish(finalDone.status === 'canceled' ? '已取消' : '检索未完成');
          if (finalDone.retryable && protocolRequestId) {
            actionWrap.innerHTML = '';
            actionWrap.style.display = '';
            const retryBtn = document.createElement('button');
            retryBtn.type = 'button';
            retryBtn.textContent = '继续 / 重试';
            retryBtn.style.cssText = 'font-size:12px;padding:3px 10px;border-radius:6px;border:1px solid var(--line);background:var(--surface2);cursor:pointer;';
            retryBtn.addEventListener('click', async () => {
              retryBtn.disabled = true;
              retryBtn.textContent = '正在续跑…';
              try {
                userCanceled = false;
                streamAbort = new AbortController();
                const resumeRes = await fetch(API + '/chat/protocol/' + protocolRequestId + '/resume', {
                  method: 'POST',
                  headers: { Authorization: 'Bearer ' + state.token, 'Content-Type': 'application/json' },
                  body: JSON.stringify({ after: protocolSeq, retry: true, api_key: apiConfig.api_key || null }),
                  signal: streamAbort.signal
                });
                if (!resumeRes.ok || !resumeRes.body) throw new Error('续跑失败');
                finished = false;
                showCancelAction(protocolRequestId);
                const resumed = await consumeStream(resumeRes);
                clearAction();
                applyFinalState(resumed.citations, resumed.protocolDone);
              } catch (resumeErr) {
                clearAction();
                if (userCanceled || (resumeErr && resumeErr.name === 'AbortError')) {
                  live.bubble.classList.remove('thinking');
                  live.body.innerHTML = renderText(answer ? answer + '\n\n⚠️ 已取消本次标准检索。' : '⚠️ 已取消本次标准检索。');
                  finish('已取消');
                } else {
                  retryBtn.disabled = false;
                  retryBtn.textContent = '继续 / 重试';
                }
              }
            });
            actionWrap.appendChild(retryBtn);
          }
        } else if (answer) {
          const assistantMessage = { role: 'assistant', content: answer, citations: finalCitations, time: now() };
          conv.messages.push(assistantMessage);
          conv.updatedAt = assistantMessage.time;
          saveState();
          live.time.textContent = formatTime(assistantMessage.time);
          finish('思考已完成');
          renderHistory(mode);
          renderProjects();
          clearAttachments(mode);
        } else {
          live.bubble.classList.remove('thinking');
          live.body.innerHTML = '⚠️ 未收到回复，请稍后重试。';
          finish('未收到回复');
        }
      };
      applyFinalState(citations, protocolDone);
    } catch (error) {
      if (interrupted) return;
      clearAction();
      live.bubble.classList.remove('thinking');
      if (userCanceled || (error && error.name === 'AbortError')) {
        live.body.innerHTML = renderText(answer ? answer + '\n\n⚠️ 已取消本次标准检索。' : '⚠️ 已取消本次标准检索。');
        finish('已取消');
      } else {
        console.error(error);
        live.body.innerHTML = '⚠️ 对话服务暂时不可用，请稍后重试。';
        finish('回复失败');
      }
    } finally {
      clearInterval(timer);
      cfg.send.disabled = false;
      cfg.input.focus();
    }
  }
  function openParamForm(mode, form) {
    const backdrop = document.createElement('div');
    backdrop.className = 'modal-backdrop open';
    const modal = document.createElement('div');
    modal.className = 'modal';
    const head = document.createElement('div');
    head.className = 'modal-head';
    head.innerHTML = '<div><div class="settings-title">' + escapeHtml(form.title || '填写参数') + '</div>'
      + '<p>' + escapeHtml(form.hint || '') + '</p></div>';
    const close = document.createElement('button');
    close.className = 'close-btn';
    close.textContent = '×';
    head.appendChild(close);
    const formEl = document.createElement('form');
    formEl.className = 'modal-grid';
    (form.fields || []).forEach(field => {
      const wrap = document.createElement('div');
      wrap.className = 'field';
      const label = document.createElement('label');
      label.textContent = (field.label || field.name) + (field.required ? '' : '（可选）');
      wrap.appendChild(label);
      let input;
      if (field.type === 'select') {
        input = document.createElement('select');
        (field.options || []).forEach(opt => {
          const option = document.createElement('option');
          option.value = opt;
          option.textContent = opt;
          if (field.default === opt) option.selected = true;
          input.appendChild(option);
        });
      } else {
        input = document.createElement('input');
        input.type = field.type === 'integer' || field.type === 'number' ? 'number' : 'text';
        if (field.type === 'integer') input.step = '1';
        if (field.type === 'number') input.step = 'any';
        if (field.placeholder) input.placeholder = field.placeholder;
        if (field.default !== undefined && field.default !== null) input.value = String(field.default);
      }
      input.name = field.name;
      input.required = !!field.required;
      wrap.appendChild(input);
      formEl.appendChild(wrap);
    });
    const actions = document.createElement('div');
    actions.className = 'modal-actions';
    const cancel = document.createElement('button');
    cancel.type = 'button';
    cancel.className = 'text-btn';
    cancel.textContent = '取消';
    const submit = document.createElement('button');
    submit.type = 'submit';
    submit.className = 'primary-btn';
    submit.textContent = '开始运行';
    actions.appendChild(cancel);
    actions.appendChild(submit);
    formEl.appendChild(actions);
    modal.appendChild(head);
    modal.appendChild(formEl);
    backdrop.appendChild(modal);
    document.body.appendChild(backdrop);
    const closeModal = () => backdrop.remove();
    close.addEventListener('click', closeModal);
    cancel.addEventListener('click', closeModal);
    backdrop.addEventListener('click', event => { if (event.target === backdrop) closeModal(); });
    formEl.addEventListener('submit', event => {
      event.preventDefault();
      const parts = [];
      (form.fields || []).forEach(field => {
        const el = formEl.querySelector('[name="' + field.name + '"]');
        if (!el) return;
        const value = String(el.value || '').trim();
        if (!value) return;
        parts.push((field.label || field.name) + '：' + value);
      });
      if (!parts.length) return;
      const message = (form.submit_prefix || '') + parts.join('；');
      closeModal();
      const cfg = modes[mode];
      if (cfg && cfg.input) {
        cfg.input.value = message;
        sendMessage(mode);
      }
    });
  }
  $$('[data-nav]').forEach(el => el.addEventListener('click', event => {
    event.preventDefault();
    const target = el.dataset.nav;
    if (target === 'login' && !state.isGuest && !interrupted) {
      logoutToLogin();
      return;
    }
    show(target);
  }));
  $$('[data-function]').forEach(el => el.addEventListener('click', () => {
    show('work');
    setWorkTool({ '习题解答': 'homework', '标准检索': 'search' }[el.dataset.function] || null);
    const input = modes.work.input;
    input.value = { '习题解答': '请帮我解答这道题：', '标准检索': '请帮我检索相关标准：' }[el.dataset.function] || '';
    input.focus();
  }));
  const workFeatureChip = $('#workFeature');
  if (workFeatureChip) workFeatureChip.addEventListener('click', () => {
    if (state.workTool) setWorkTool(null);
  });
  $$('#view-chat .prompt').forEach(button => button.addEventListener('click', () => {
    modes.chat.input.value = button.textContent.trim();
    sendMessage('chat');
  }));
  Object.keys(modes).forEach(mode => {
    const cfg = modes[mode];
    cfg.send.addEventListener('click', () => sendMessage(mode));
    cfg.input.addEventListener('keydown', event => {
      if (event.key === 'Enter' && !event.shiftKey) { event.preventDefault(); sendMessage(mode); }
    });
    setupConversationMenu(mode);
  });
  ui.newChat.addEventListener('click', () => startNewConversation(state.currentView === 'work' ? 'work' : 'chat'));
  ui.toggleProjectsAll.addEventListener('click', () => {
    state.projectsCollapsed = !state.projectsCollapsed;
    renderProjects();
  });
  ui.toggleHistoryAll.addEventListener('click', () => {
    state.historyCollapsed = !state.historyCollapsed;
    renderHistory(state.secondaryMode);
  });  ui.newProjectBtn.addEventListener('click', async () => {
    const value = prompt('新建项目名称', '');
    if (value === null || !value.trim()) return;
    try {
      await ensureToken();
      const res = await fetch(API + '/projects/', {
        method: 'POST',
        headers: { Authorization: 'Bearer ' + state.token, 'Content-Type': 'application/json' },
        body: JSON.stringify({ name: value.trim() })
      });
      if (!res.ok) throw new Error('创建项目失败');
      const row = await res.json();
      state.projects.push({
        id: row.id, title: row.name, pinned: Boolean(row.pinned),
        createdAt: Date.parse(row.created_at) || now(), updatedAt: Date.parse(row.updated_at) || now(),
        files: [], conversationFiles: [], collapsed: false
      });
      state.activeProject = row.id;
      saveProjects();
      renderProjects();
    } catch (error) {
      console.error(error);
      alert('项目创建失败，请稍后重试');
    }
  });
  const libraryDrop = $('#libraryDrop');
  const libraryInput = $('#libraryFileInput');
  if (libraryDrop && libraryInput) {
    libraryDrop.addEventListener('click', () => libraryInput.click());
    libraryInput.addEventListener('change', () => {
      uploadLibraryFiles([...libraryInput.files]);
      libraryInput.value = '';
    });
  }
    ui.togglePrimary.addEventListener('click', () => setPrimaryCollapsed(!document.body.classList.contains('sidebar-collapsed')));
  ui.toggleSecondary.addEventListener('click', () => setSecondaryOpen(false));
  ui.openSecondaryRail.addEventListener('click', () => setSecondaryOpen(true));
  ui.menuBtn.addEventListener('click', () => { ui.sidebar.classList.toggle('open'); syncOverlay(); });
  ui.overlay.addEventListener('click', () => { ui.sidebar.classList.remove('open'); if (state.currentView === 'chat' || state.currentView === 'work') setSecondaryOpen(false); syncOverlay(); });
  document.addEventListener('click', event => {
    if (!event.target.closest('.conversation-actions')) closeMenus();
  });
  document.addEventListener('keydown', event => {
    if (event.key === 'Escape') {
      closeMenus();
      ui.sidebar.classList.remove('open');
      if (state.currentView === 'chat' || state.currentView === 'work') setSecondaryOpen(false);
      syncOverlay();
    }
  });
  $$('[data-setting]').forEach(el => el.addEventListener('click', () => {
    $$('[data-setting]').forEach(btn => btn.classList.toggle('active', btn === el));
    $$('.settings-section').forEach(section => section.classList.toggle('active', section.dataset.settingPanel === el.dataset.setting));
  }));
  const modal = $('#apiModal');
  const openApi = $('#openApiBtn');
  const closeApi = $('#closeApiBtn');
  if (openApi) openApi.addEventListener('click', () => modal.classList.add('open'));
  if (closeApi) closeApi.addEventListener('click', () => modal.classList.remove('open'));
  if (modal) modal.addEventListener('click', event => { if (event.target === modal) modal.classList.remove('open'); });
  $$('[data-theme-choice]').forEach(el => el.addEventListener('click', () => {
    $$('[data-theme-choice]').forEach(btn => btn.classList.toggle('active', btn === el));
    let theme = el.dataset.themeChoice;
    if (theme === 'system') theme = matchMedia('(prefers-color-scheme: dark)').matches ? 'dark' : 'light';
    document.documentElement.dataset.theme = theme;
  }));
  let authMode = 'login';
  const loginEmail = $('#loginEmail');
  const loginPassword = $('#loginPassword');
  const loginSubmit = $('#loginSubmit');
  const guestLoginBtn = $('#guestLoginBtn');
  const loginError = $('#loginError');
  const displayNameField = $('#displayNameField');
  const displayNameInput = displayNameField ? displayNameField.querySelector('input') : null;
  function setAuthMode(mode) {
    authMode = mode;
    $$('#authTabs button').forEach(btn => btn.classList.toggle('active', btn.dataset.authMode === mode));
    if (displayNameField) displayNameField.style.display = mode === 'register' ? 'block' : 'none';
    if (loginSubmit) loginSubmit.textContent = mode === 'register' ? '注册' : '登录';
    if (loginError) { loginError.style.display = 'none'; loginError.textContent = ''; }
  }
  async function finishAuth(data) {
    const guestToken = state.isGuest && sessionStorage.getItem(TOKEN_KEY);
    if (guestToken && guestToken !== data.access_token) {
      // A successful registration must be retried as a login if the claim request fails.
      if (authMode === 'register') setAuthMode('login');
      const claim = await fetch(API + '/auth/claim', {
        method: 'POST', headers: { Authorization: 'Bearer ' + data.access_token, 'Content-Type': 'application/json' },
        body: JSON.stringify({ guest_token: guestToken })
      });
      if (!claim.ok) {
        if (claim.status !== 401 || !confirm('游客凭据已过期，无法迁移游客记录。仍要登录正式账号吗？')) {
          throw new Error('游客记录未能迁移，已保留原登录信息。请重试登录。');
        }
      }
    }
    const resume = interrupted?.userId === data.user_id ? interrupted : null;
    loginPassword.value = '';
    interrupted = null;
    state.token = data.access_token;
    saveToken(state.token, true);
    sessionStorage.removeItem('user');
    state.isGuest = false;
    state.conversations = [];
    state.active = resume?.active || { chat: null, work: null };
    state.projects = [];
    state.attachments = { chat: [], work: [] };
    await loadUserProfile();
    await loadProjectsFromServer();
    await loadSessionsFromServer();
    updateAuthNav();
    const mode = resume?.mode === 'work' ? 'work' : 'chat';
    show(mode);
    if (resume?.text) modes[mode].input.value = resume.text;
  }
  async function logoutToLogin() {
    interrupted = null;
    for (const cfg of Object.values(modes)) cfg.input.value = '';
    clearToken();
    state.token = null;
    state.isGuest = true;
    state.user = { display_name: '游客', email: '' };
    state.conversations = [];
    state.active = { chat: null, work: null };
    state.projects = [];
    state.attachments = { chat: [], work: [] };
    state.sessionModes = {};
    setWorkTool(null);
    localStorage.removeItem(CONV_KEY);
    localStorage.removeItem(LEGACY_CONV_KEY);
    localStorage.removeItem(ACTIVE_KEY);
    localStorage.removeItem(PROJECT_KEY);
    localStorage.removeItem(SESSION_MODES_KEY);
    localStorage.removeItem('user');
    sessionStorage.removeItem('user');
    updateProfileUI();
    updateAuthNav();
    show('login');
  }
  $$('#authTabs button').forEach(btn => btn.addEventListener('click', () => setAuthMode(btn.dataset.authMode)));
  const toggleLoginPassword = $('#toggleLoginPassword');
  if (toggleLoginPassword) toggleLoginPassword.addEventListener('click', () => {
    const input = $('#loginPassword');
    if (!input) return;
    const show = input.type === 'password';
    input.type = show ? 'text' : 'password';
    toggleLoginPassword.textContent = show ? '🙈' : '👁';
    toggleLoginPassword.title = show ? '隐藏密码' : '显示密码';
    toggleLoginPassword.setAttribute('aria-label', toggleLoginPassword.title);
  });
  if (loginSubmit) loginSubmit.addEventListener('click', async () => {
    const email = loginEmail.value.trim();
    const password = loginPassword.value;
    loginError.style.display = 'none';
    if (!email || !password) {
      loginError.textContent = '请输入邮箱和密码';
      loginError.style.display = 'block';
      return;
    }
    if (authMode === 'register' && (password.length < 8 || !/[0-9]/.test(password) || !/[A-Za-z]/.test(password))) {
      loginError.textContent = '密码至少8位，且包含数字和字母';
      loginError.style.display = 'block';
      return;
    }
    loginSubmit.disabled = true;
    try {
      const path = authMode === 'register' ? '/auth/register' : '/auth/login';
      const body = authMode === 'register'
        ? { email, password, display_name: (displayNameInput.value || email.split('@')[0]).trim() }
        : { email, password };
      const res = await fetch(API + path, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) throw new Error(data.detail || '认证失败');
      await finishAuth(data);
    } catch (error) {
      loginError.textContent = error.message || '认证失败';
      loginError.style.display = 'block';
    } finally {
      loginSubmit.disabled = false;
    }
  });
  if (guestLoginBtn) guestLoginBtn.addEventListener('click', async () => {
    guestLoginBtn.disabled = true;
    try {
      if (interrupted) await logoutToLogin();
      await ensureToken();
      await loadUserProfile();
      await loadProjectsFromServer();
      await loadSessionsFromServer();
      updateAuthNav();
      show('chat');
    } catch (error) {
      loginError.textContent = '游客登录失败，请稍后重试';
      loginError.style.display = 'block';
    } finally {
      guestLoginBtn.disabled = false;
    }
  });
  const profileChip = $('#profileChip');
  if (profileChip) profileChip.addEventListener('click', () => {
    show('settings');
    $$('.settings-nav button').forEach(btn => btn.classList.toggle('active', btn.dataset.setting === 'user'));
    $$('.settings-section').forEach(section => section.classList.toggle('active', section.dataset.settingPanel === 'user'));
    updateProfileUI();
  });
  $$('.avatar-color').forEach(btn => btn.addEventListener('click', () => {
    state.avatarColor = btn.dataset.avatarColor;
    localStorage.setItem('profile_avatar_color', state.avatarColor);
    updateProfileUI();
  }));
  const saveProfileBtn = $('#saveProfileBtn');
  if (saveProfileBtn) saveProfileBtn.addEventListener('click', async () => {
    const input = $('#profileNameInput');
    const name = input.value.trim();
    const message = $('#profileMessage');
    if (!name) { message.textContent = '显示名称不能为空'; message.classList.add('error'); return; }
    saveProfileBtn.disabled = true;
    try {
      await ensureToken();
      const res = await fetch(API + '/auth/me', {
        method: 'PATCH',
        headers: { Authorization: 'Bearer ' + state.token, 'Content-Type': 'application/json' },
        body: JSON.stringify({ display_name: name })
      });
      if (!res.ok) throw new Error('保存失败');
      state.user = { ...state.user, display_name: name };
      saveUserRecord(state.user);
      updateProfileUI();
      message.textContent = '用户信息已保存';
      message.classList.remove('error');
    } catch (error) {
      console.error(error);
      message.textContent = '保存失败，请稍后重试';
      message.classList.add('error');
    } finally {
      saveProfileBtn.disabled = false;
    }
  });
  const changePasswordBtn = $('#changePasswordBtn');
  if (changePasswordBtn) changePasswordBtn.addEventListener('click', async () => {
    const current = $('#currentPassword').value;
    const next = $('#newPassword').value;
    const confirm = $('#confirmPassword').value;
    const message = $('#passwordMessage');
    message.classList.remove('error');
    if (!current || !next || !confirm) { message.textContent = '请完整填写密码信息'; message.classList.add('error'); return; }
    if (next.length < 8 || !/[0-9]/.test(next) || !/[A-Za-z]/.test(next)) { message.textContent = '新密码至少 8 位，且包含数字和字母'; message.classList.add('error'); return; }
    if (next !== confirm) { message.textContent = '两次输入的新密码不一致'; message.classList.add('error'); return; }
    changePasswordBtn.disabled = true;
    try {
      await ensureToken();
      const res = await fetch(API + '/auth/me/password', {
        method: 'POST',
        headers: { Authorization: 'Bearer ' + state.token, 'Content-Type': 'application/json' },
        body: JSON.stringify({ current_password: current, new_password: next })
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) throw new Error(data.detail || '修改失败');
      $('#currentPassword').value = '';
      $('#newPassword').value = '';
      $('#confirmPassword').value = '';
      message.textContent = '密码已修改';
    } catch (error) {
      message.textContent = error.message || '修改失败';
      message.classList.add('error');
    } finally {
      changePasswordBtn.disabled = false;
    }
  });
  const saveApiConfigBtn = $('#saveApiConfigBtn');
  if (saveApiConfigBtn) saveApiConfigBtn.addEventListener('click', () => {
    const config = {
      display_name: $('#apiDisplayName').value.trim(),
      model: $('#apiModel').value.trim(),
      api_base_url: $('#apiBaseUrl').value.trim(),
      api_key: $('#apiKey').value.trim()
    };
    localStorage.setItem('wa_api_config_v1', JSON.stringify(config));
    const message = $('#apiConfigMessage');
    message.textContent = 'API 配置已保存';
    message.classList.remove('error');
  });
    [['chat', 'chatAttachBtn', 'chatFileInput'], ['work', 'workAttachBtn', 'workFileInput']].forEach(([mode, buttonId, inputId]) => {
    const button = document.getElementById(buttonId);
    const input = document.getElementById(inputId);
    if (!button || !input) return;
    button.addEventListener('click', () => input.click());
    input.addEventListener('change', () => {
      uploadAttachments(mode, [...input.files]);
      input.value = '';
    });
  });
    window.addEventListener('resize', () => {
    if (innerWidth > 900) ui.secondary.classList.remove('open');
    else if (!ui.secondary.classList.contains('collapsed') && !ui.secondary.classList.contains('hidden')) ui.secondary.classList.add('open');
    syncOverlay();
  });
  window.addEventListener('storage', event => {
    if (event.key === TOKEN_KEY && event.newValue !== state.token) location.reload();
  });
  setPrimaryCollapsed(true);
  try {
    await ensureToken();
    await loadUserProfile();
    await loadProjectsFromServer();
    await loadSessionsFromServer();
    updateAuthNav();
    show('chat');
  } catch (error) {
    if (!interrupted) {
      show('login');
      loginError.textContent = '暂时无法加载账号和历史记录，请刷新重试。';
      loginError.style.display = 'block';
    }
  }
  if (innerWidth <= 900) setSecondaryOpen(false);
})();
