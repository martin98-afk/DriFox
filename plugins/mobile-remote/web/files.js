'use strict';

// 文件传输沿用配对请求头，浏览器只接收 Blob，不给文件路径或设备凭证生成公网链接。
window.remoteFiles = (() => {
  const panel = $('fileSheet');
  let folder = '', directory = {}, selection, objectUrl, editor, original, revision;
  let epoch = 0, pending, writing = false;
  const transfers = new Set();
  const size = n => n < 1024 ? n + ' B' : n < 1048576 ? Math.ceil(n/1024) + ' KB' : (n/1048576).toFixed(1) + ' MB';
  const date = new Intl.DateTimeFormat('zh-CN', {month:'short',day:'numeric',hour:'2-digit',minute:'2-digit'});

  function notice(message = '', error = false) {
    const box = $('fileNotice');
    box.hidden = !message;
    box.textContent = message;
    box.classList.toggle('error', error);
  }
  function placeholder(title, detail = '', glyph = 'document') {
    const box = node('div', null, 'file-empty');
    box.append(icon(glyph), node('strong', title), node('small', detail));
    return box;
  }
  function scope() {
    return online && !switching && sessionId && windowId ? {window_id:windowId,session_id:sessionId} : {};
  }
  async function request(action, path, file, signal) {
    const owner = token;
    const headers = {Authorization:'Bearer ' + owner};
    if (file) {
      headers['X-Folder'] = encodeURIComponent(path);
      headers['X-Filename'] = encodeURIComponent(file.name);
    } else headers['Content-Type'] = 'application/json';
    const response = await fetch('/api/files/' + action, {
      method:'POST', headers, signal, cache:'no-store',
      body:file || JSON.stringify({path, project:$('currentProject').textContent,...scope()})
    });
    if (response.status === 401 && owner === token) logout('设备需要重新配对');
    const json = response.headers.get('Content-Type')?.startsWith('application/json');
    const data = json ? await response.json() : await response.blob();
    if (owner !== token) throw new Error('已断开连接');
    if (!response.ok || (json && !data.ok)) throw new Error(data.error || '文件传输失败');
    return data;
  }
  async function download(path, button) {
    const controller = new AbortController();
    transfers.add(controller);
    button.disabled = true;
    try {
      const file = await request('download', path, null, controller.signal);
      const link = node('a');
      link.href = URL.createObjectURL(file);
      link.download = path.split(/[\\/]/).pop();
      document.body.append(link);
      link.click();
      link.remove();
      setTimeout(() => URL.revokeObjectURL(link.href), 60000);
    } catch (e) {
      if (token) panel.open ? notice(e.message, true) : notify(e.message);
    } finally {
      button.disabled = false;
      transfers.delete(controller);
    }
  }

  function fileButton(path, label) {
    const btn = node('button', label || path.split(/[\\/]/).pop(), 'file-link');
    btn.title = '下载 ' + path;
    btn.setAttribute('aria-label', '下载 ' + btn.textContent);
    btn.append(icon('download'));
    btn.onclick = () => download(path, btn);
    return btn;
  }
  function appendLink(parent, part) {
    const link = part.match(/^!?\[([^\]]*)\]\((.+)\)$/);
    const code = part.match(/^\x60(.+)\x60$/);
    if (link || code) {
      let path = (link ? link[2] : code[1]).replace(/^<(.+)>$/, '$1');
      if (/^(?:file:\/\/|sandbox:)/i.test(path)) path = path.replace(/^(?:file:\/\/|sandbox:)/i,'').replace(/^\/([A-Za-z]:)/,'$1');
      if (/^[a-z][\w+.-]+:(?![\\/])/i.test(path) || path.includes('://') || path.startsWith('//')) return false;
      if (link) {
        try { path = decodeURIComponent(path); } catch {}
      }
      if (!link && !/\.[a-z0-9]{1,10}$/i.test(path)) return false;
      if (link && (path.startsWith('#') || !/[\\/.]/.test(path))) return false;
      if (!link && !/[\\/]/.test(path) && !/\.(?:docx?|xlsx?|pptx?|pdf|zip|md|txt|csv|png|jpe?g|webp|mp[34]|wav|html|json|py)$/i.test(path)) return false;
      if (!path || path.endsWith('/')) return false;
      parent.append(fileButton(path, link ? link[1] : path));
      return true;
    }
    // 裸路径只匹配带文件扩展名的完整路径，避开网址、行内格式和普通正文。
    if (part.length > 4 && part.startsWith('**') && part.endsWith('**')) {
      const strong = node('strong');
      if (!appendLink(strong, part.slice(2,-2))) return false;
      parent.append(strong);
      return true;
    }
    const pattern = /(^|[\s：:（(，])((?:[a-zA-Z]:[\\/]|\/(?!\/)|\.\/|[\w\u3400-\u9fff.-]+[\\/])[^\s<>，。；：、()（）\x60*?"]+\.[a-zA-Z0-9]{1,10})(?=$|[\s，。；、)）,.!！])/g;
    let end = 0;
    for (const match of part.matchAll(pattern)) {
      parent.append(document.createTextNode(part.slice(end, match.index) + match[1]), fileButton(match[2], match[2]));
      end = match.index + match[0].length;
    }
    if (end) parent.append(document.createTextNode(part.slice(end)));
    return !!end;
  }

  function dirty() { return editor && !editor.readOnly && editor.value !== original; }
  function canLeave() {
    if (writing) { notice('正在写入电脑，请稍候'); return false; }
    return !dirty() || confirm('有尚未保存的编辑，确定放弃修改？');
  }
  function clearPreview() {
    pending?.abort();
    epoch++;
    if (objectUrl) URL.revokeObjectURL(objectUrl);
    objectUrl = selection = editor = original = revision = null;
    panel.classList.remove('previewing');
    $('fileActions').hidden = true;
    $('filePdf').hidden = true;
    $('filePdf').removeAttribute('href');
    $('fileName').textContent = $('fileInfo').textContent = '';
    $('fileViewer').replaceChildren(placeholder('选择文件预览', '可查看文本、图片、PDF 和音视频'));
    $('fileEntries').querySelector('.selected')?.classList.remove('selected');
  }
  function reset() {
    clearPreview();
    panel.close();
    writing = false;
    folder = '';
    directory = {};
    $('filePicker').value = $('fileSearch').value = $('fileCount').textContent = '';
    $('fileEntries').replaceChildren();
    $('fileCrumbs').replaceChildren();
    $('fileScope').textContent = '';
    $('fileUpload').hidden = $('fileUse').hidden = true;
    notice();
    if (!token) for (const transfer of transfers) transfer.abort();
  }
  function renderEntries() {
    const list = $('fileEntries');
    const query = $('fileSearch').value.trim().toLowerCase();
    const items = (directory.items || []).filter(i => i.name.toLowerCase().includes(query));
    $('fileCount').textContent = items.length + (folder ? ' 项' : ' 个位置');
    list.replaceChildren();
    if (!items.length) list.append(placeholder(query ? '没有匹配的文件' : '这里还没有文件',
      !query && directory.write ? '点击上传或拖入文件' : '', 'folder'));
    let offset = 0;
    function more() {
      const rows = document.createDocumentFragment();
      for (const item of items.slice(offset, offset + 100)) {
        const row = node('div', null, 'file-row');
        if (item.path === selection?.path) row.classList.add('selected');
        const open = node('button', null, 'file-open');
        open.title = item.path;
        const mark = node('i', null, item.dir ? 'folder' : '');
        mark.append(icon(item.dir ? 'folder' : /\.(png|webp|jpe?g|gif)$/i.test(item.name) ? 'photo' : 'document'));
        const info = node('span');
        info.append(node('strong',item.project ? '当前项目 · ' + item.name : item.name), node('small',folder ?
          (item.dir ? '文件夹' : size(item.size)) + ' · ' + date.format(item.time*1000) :
          (item.write ? '可编辑' : '只读') + ' · ' + item.path));
        open.append(mark, info);
        open.onclick = () => item.dir ? browse(item.path) : preview(item, row);
        row.append(open);
        if (item.dir) open.append(icon('right'));
        else {
          const get = node('button', null, 'file-download');
          get.append(icon('download'));
          get.title = '下载 ' + item.name;
          get.setAttribute('aria-label', get.title);
          get.onclick = () => download(item.path, get);
          row.append(get);
        }
        rows.append(row);
      }
      offset += 100;
      if (offset < items.length) {
        const next = node('button','显示更多文件');
        next.onclick = () => { next.remove(); more(); };
        rows.append(next);
      }
      list.append(rows);
    }
    more();
    if (!folder) list.append(node('p','当前会话项目自动提供只读访问；额外路径及编辑权限在电脑「设置 → 远程对话 → 文件共享」管理。','file-help'));
  }
  async function browse(path, message = '', error = false) {
    if (!canLeave()) return;
    clearPreview();
    const current = epoch;
    notice('正在读取文件夹…');
    pending = new AbortController();
    try {
      const data = await api('/api/files/list', {path,...scope()}, '', pending);
      if (current !== epoch) return;
      folder = path;
      directory = data;
      $('fileScope').textContent = path ? (data.write ? '可编辑' : '只读') + ' · ' + path : '已共享的位置';
      $('fileUpload').hidden = $('fileUse').hidden = !data.write;
      $('fileSearch').value = '';
      const nav = $('fileCrumbs');
      nav.replaceChildren();
      for (const item of [{name:'我的电脑',path:''}, ...(data.crumbs || [])]) {
        const button = node('button', item.name);
        button.onclick = () => browse(item.path);
        if (nav.childElementCount) nav.append(icon('right'));
        nav.append(button);
      }
      nav.scrollLeft = nav.scrollWidth;
      renderEntries();
      $('fileEntries').scrollTop = 0;
      notice(message, error);
    } catch (e) { if (current === epoch) notice(e.message, true); }
  }
  async function preview(item, row) {
    if (!canLeave()) return;
    clearPreview();
    notice();
    selection = item;
    row.classList.add('selected');
    panel.classList.add('previewing');
    const current = epoch, view = $('fileViewer');
    $('fileActions').hidden = false;
    $('fileEdit').hidden = $('fileSave').hidden = true;
    $('fileName').textContent = item.name;
    $('fileName').title = item.name;
    $('fileInfo').textContent = size(item.size);
    view.replaceChildren(placeholder('正在读取…'));
    pending = new AbortController();
    try {
      const data = await request('preview', item.path, null, pending.signal);
      if (current !== epoch) return;
      if (data instanceof Blob) {
        const tag = {image:'img',audio:'audio',video:'video',application:'iframe'}[data.type.split('/')[0]];
        const media = node(tag);
        media.title = item.name;
        media.controls = true;
        media.onerror = () => {
          if (current === epoch) view.replaceChildren(placeholder('浏览器无法预览', '请下载原文件后查看'));
        };
        objectUrl = URL.createObjectURL(data);
        if (tag === 'iframe') {
          $('filePdf').href = objectUrl;
          $('filePdf').hidden = false;
          // 移动 WebKit 的内嵌阅读器可能只显示白页。支持 PDF 图像解码时直接展示首页。
          if (matchMedia('(max-width:760px)').matches) {
            const cover = node('img', null, 'pdf-cover');
            cover.alt = item.name + ' · 首页';
            cover.src = objectUrl;
            try {
              await cover.decode();
              if (current !== epoch) return;
              $('fileInfo').textContent = size(item.size) + ' · 首页';
              view.replaceChildren(cover);
              return;
            } catch {
              if (current !== epoch) return;
            }
          }
        }
        media.src = objectUrl;
        view.replaceChildren(media);
      } else {
        editor = node('textarea');
        editor.spellcheck = false;
        editor.autocapitalize = 'off';
        editor.setAttribute('aria-label', '文件内容');
        editor.readOnly = true;
        editor.value = data.text;
        original = editor.value;
        revision = data.revision;
        view.replaceChildren(editor);
        $('fileEdit').hidden = !directory.write || !data.editable;
        $('fileInfo').textContent = size(data.size) + ' · UTF-8' + ($('fileEdit').hidden ? ' · 只读' : '');
      }
    } catch (e) {
      if (current === epoch) view.replaceChildren(placeholder('无法预览', e.message));
    }
  }
  function edit(active) {
    editor.readOnly = !active;
    $('fileEdit').hidden = active;
    $('fileSave').hidden = !active;
    if (active) editor.focus();
  }
  async function save() {
    if (writing || !editor) return;
    const current = epoch;
    writing = editor.readOnly = true;
    notice('正在保存…');
    try {
      const data = await api('/api/files/save', {path:selection.path, text:editor.value, revision,...scope()});
      if (current !== epoch) return;
      revision = data.revision;
      original = editor.value;
      selection.size = data.size;
      selection.time = Date.now()/1000;
      $('fileInfo').textContent = size(data.size) + ' · UTF-8';
      edit(false);
      renderEntries();
      notice('已保存到电脑');
    } catch (e) {
      if (current === epoch) { editor.readOnly = false; notice(e.message, true); }
    } finally { if (current === epoch) writing = false; }
  }
  async function upload(files) {
    if (!files.length || !directory.write || !canLeave()) return;
    clearPreview();
    const current = epoch, errors = [];
    writing = true;
    pending = new AbortController();
    for (const [index,file] of files.entries()) {
      notice('正在上传 ' + (index+1) + '/' + files.length + ' · ' + file.name);
      try {
        if (file.size > 256*1024*1024) throw new Error('单个文件最大 256 MiB');
        await request('upload', folder, file, pending.signal);
      } catch (e) { errors.push(file.name + ' · ' + e.message); }
      if (current !== epoch) return;
    }
    writing = false;
    browse(folder, '已上传 ' + (files.length-errors.length) + ' 个文件' +
      (errors.length ? '。' + errors.join('。') : ''), !!errors.length);
  }

  $('browseBtn').onclick = () => { panel.showModal(); browse(''); };
  $('fileClose').onclick = () => { if (canLeave()) reset(); };
  $('fileBack').onclick = () => { if (canLeave()) { clearPreview(); notice(); } };
  $('fileRefresh').onclick = () => browse(folder);
  $('fileSearch').oninput = renderEntries;
  $('fileEdit').onclick = () => edit(true);
  $('fileSave').onclick = save;
  $('fileGet').onclick = () => download(selection.path, $('fileGet'));
  $('fileUpload').onclick = () => { if (!writing) $('filePicker').click(); };
  $('filePicker').onchange = e => { const files = Array.from(e.target.files); e.target.value = ''; upload(files); };
  $('fileUse').onclick = () => {
    const input = $('input');
    const draft = input.value + (input.value ? '\n' : '') + '请将生成的文件保存到「' + folder + '」，并在回复中提供完整路径的 Markdown 下载链接。';
    if (!sessionId || input.disabled || draft.length > input.maxLength) return notice('请先打开可输入的会话，并预留草稿空间', true);
    if (!canLeave()) return;
    reset();
    input.value = draft;
    input.dispatchEvent(new Event('input'));
    input.focus();
  };
  panel.oncancel = e => { e.preventDefault(); (selection ? $('fileBack') : $('fileClose')).click(); };
  panel.ondragover = e => { e.preventDefault(); panel.classList.toggle('dragging', !!directory.write); };
  panel.ondragleave = () => panel.classList.remove('dragging');
  panel.ondrop = e => {
    e.preventDefault();
    panel.classList.remove('dragging');
    if (!directory.write) return notice('请先进入可编辑的文件夹', true);
    upload(Array.from(e.dataTransfer.files));
  };
  panel.onkeydown = e => {
    if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 's' && editor && !editor.readOnly) {
      e.preventDefault();
      save();
    }
  };
  window.addEventListener('beforeunload', e => {
    if (dirty() || writing) { e.preventDefault(); e.returnValue = ''; }
  });
  return {appendLink, reset, scopeChanged() {
    if (!panel.open) return;
    if(dirty() || writing) { notice('会话已切换，当前编辑仍保留；保存或关闭后刷新项目目录。'); return; }
    browse('');
  }};
})();
