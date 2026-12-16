const el = id => document.getElementById(id);

const confirmBox = el('confirm');
const developer = el('developer');
el('mobile-developer').addEventListener('click', () => showDeveloper());
const candidates = el('candidates');
const sampleList = el('sample-candidates');
const sampleButtons = [...document.querySelectorAll('[data-sample]')];
const preview = el('preview');
const groups = [...document.querySelectorAll('[data-kind]')];
const portForm = el('port-form');
const csrf = document.querySelector('meta[name="csrf-token"]').content;
const client = [...crypto.getRandomValues(new Uint8Array(16))].map(x => x.toString(16).padStart(2, '0')).join('');
const steps = [...document.querySelectorAll('[data-axis]')];
const stopButtons = [el('stop'), el('stop-developer')];
const moves = new Set(['home', 'jog', 'write']);
let modelProviders = [];
const modelVersions = {
  routerteam: [
    ['gpt-6-astra', 'GPT 6 Astra'],
    ['gpt-6.2-astra', 'GPT 6.2 Astra'],
    ['gpt-6.3-astra', 'GPT 6.3 Astra'],
  ],
  gemini: [
    ['gemini-4-hydrogen', 'Gemini 4 Hydrogen'],
    ['gemini-4-neon', 'Gemini 4 Neon'],
    ['gemini-4-carbon', 'Gemini 4 Carbon'],
    ['gemini-3.8-flash', 'Gemini 3.8 Flash'],
    ['gemini-3.5-flash-lite', 'Gemini 3.5 Flash-Lite'],
  ],
};
let modelReturn = null;
let state = null;
let online = false;
let requestPending = false;
let category = 'single';
let taskId = '';
let initialTaskSelection = true;
let sampleId = '';
let candidateKey;
let messageOverride = '';
let version = 0;
let displayedPort;
let scanningPorts = false;
let progressMarker = '';
let progressSeenAt = performance.now();

async function api(path, data) {
  const options = {cache: 'no-store', signal: AbortSignal.timeout(4500)};
  if (data !== undefined) {
    options.method = 'POST';
    options.headers = {'Content-Type': 'application/json', 'X-CSRF-Token': csrf};
    options.body = JSON.stringify(data);
  }
  const response = await fetch(path, options);
  const body = response.headers.get('Content-Type')?.includes('application/json') ? await response.json() : {};
  if (!response.ok) {
    const error = new Error(body.error || '请求失败（HTTP ' + response.status + '）');
    error.status = response.status;
    throw error;
  }
  return body;
}

const selectedTask = () => category === 'sample' ? undefined : state?.tasks.find(task => task.id === taskId);
const mm = value => Number.isFinite(value) ? value.toFixed(2) + ' mm' : '—';
const motionAllowed = () => online && !requestPending && state?.port_configured && !state.busy && !state.physical_busy;

function renderTasks() {
  const tasks = state?.tasks ?? [];
  if (state && initialTaskSelection) {
    initialTaskSelection = false;
    const custom = tasks.filter(task => task.kind === 'custom');
    if (custom.length === 1) {
      category = 'custom';
      taskId = custom[0].id;
    }
  }
  const available = new Set(state ? tasks.map(task => task.kind) : ['single', 'phrase', 'couplet']);
  if (sampleButtons.length) available.add('sample');
  if (!available.has(category) && available.size) category = groups.find(group => available.has(group.dataset.kind)).dataset.kind;
  const showSamples = category === 'sample';
  candidates.hidden = showSamples;
  if (sampleList) sampleList.hidden = !showSamples;
  el('categories').hidden = available.size < 2;
  for (const group of groups) {
    group.hidden = !available.has(group.dataset.kind);
    group.disabled = Boolean(state?.busy);
    group.setAttribute('aria-pressed', String(group.dataset.kind === category));
  }
  const visible = tasks.filter(task => task.kind === category);
  if (!showSamples && !visible.some(task => task.id === taskId)) taskId = '';
  const key = visible.map(task => task.id).join('\n');
  if (key !== candidateKey) {
    candidates.replaceChildren(...visible.map(task => {
      const button = document.createElement('button');
      button.type = 'button';
      button.dataset.task = task.id;
      const text = document.createElement('span');
      text.className = 'task-text';
      text.textContent = task.text;
      button.append(text);
      if (task.variant) {
        const variant = document.createElement('small');
        variant.textContent = task.variant;
        button.append(variant);
      }
      return button;
    }));
    candidateKey = key;
  }
  candidates.dataset.category = category;
  for (const button of candidates.children) {
    button.disabled = Boolean(state?.busy);
    button.setAttribute('aria-pressed', String(button.dataset.task === taskId));
  }
  for (const button of sampleButtons) {
    button.setAttribute('aria-pressed', String(button.dataset.sample === sampleId));
  }
  const task = selectedTask();
  const sample = showSamples ? sampleButtons.find(button => button.dataset.sample === sampleId) : null;
  preview.classList.toggle('custom-preview', task?.kind === 'custom');
  const source = task ? '/preview/' + encodeURIComponent(task.id) : sample?.dataset.preview ?? '';
  if ((preview.dataset.source || '') !== source) {
    preview.dataset.source = source;
    preview.hidden = true;
    if (source) {
      preview.alt = task ? task.label + '的书写轨迹' : sample.textContent.trim();
      preview.src = source;
    } else {
      preview.removeAttribute('src');
    }
  }
}

function render() {
  const ready = motionAllowed();
  const position = state?.position;
  const paper = state?.paper_z;
  const prefix = state?.mode === 'k230' ? 'K230 无线连接' : '电脑串口直连';
  el('connection').textContent = !online ? '控制服务连接中断或尚未连接' : prefix
    + (state.physical_busy ? ' · 实体按键控制中' : !state.port_configured ? ' · 未指定串口' : ' · ' + state.port
      + (position ? ' · 位置已读取' : ' · 等待读取位置'));
  if (portForm) {
    if (state && displayedPort !== state.port) {
      displayedPort = state.port;
      el('port-input').value = state.port || '';
    }
    const editing = online && !requestPending && !state.busy;
    el('port-input').disabled = !editing;
    el('port-apply').disabled = !editing;
    el('port-refresh').disabled = !online || scanningPorts;
  }
  el('position-z').textContent = mm(position?.[2]);
  el('position-e').textContent = mm(position?.[3]);
  el('paper').textContent = paper == null ? '待设' : mm(paper);
  let statusText = state?.physical_busy ? '实体按键正在使用机械臂，网页操作会在按键任务结束后恢复。' : messageOverride || state?.message || '';
  if (!messageOverride && state?.busy && state.action === 'write' && state.progress?.total > 0) {
    const marker = state.progress.index + '/' + state.progress.total;
    if (marker !== progressMarker) {
      progressMarker = marker;
      progressSeenAt = performance.now();
    }
    const seconds = Math.floor((performance.now() - progressSeenAt) / 1000);
    statusText = '正在书写：已处理 ' + marker + ' 条指令。'
      + (seconds >= 4 ? '进度已 ' + seconds + ' 秒未更新，正在等待机械臂执行或串口应答；可按「停止」。' : '');
  } else {
    progressMarker = '';
  }
  el('status').textContent = statusText;
  renderTasks();
  const task = selectedTask();
  const needsRail = task?.travel > 0;
  const atOrigin = position && Math.hypot(position[0], position[1] - 300) <= 0.25;
  let hint = state?.tasks.length ? '选择一个字样查看轨迹。' : state ? '没有可用的书写任务。' : '正在读取可选书法…';
  if (category === 'sample') hint = '点击样张放大。';
  if (task) {
    const travel = needsRail ? '所需滑轨行程 ' + task.travel + ' mm。' : '';
    hint = travel + (!position ? '请先读取位置。' : !atOrigin ? '请先归位。'
      : paper == null ? '请先设置纸面 Z0。' : '可以开始书写。');
  }
  el('adjust-hint').textContent = !position ? '先读取位置。需要时先归位，再校准纸面。'
    : paper == null ? '可直接点动 Z 或 E；笔尖到纸面后设置 Z0。' : '需要重新校准纸面时，请在笔尖接触纸面后设置 Z0。';
  el('task-hint').textContent = hint;

  el('read').disabled = !ready;
  el('home').disabled = !ready;
  el('zero').disabled = !(ready && position);
  el('write').hidden = category === 'sample';
  el('write').disabled = !(ready && atOrigin && task && paper != null);
  for (const button of steps) {
    button.disabled = !(ready && position);
  }
  for (const button of stopButtons) {
    button.disabled = !(state?.busy && moves.has(state.action) && !state.stopping);
  }
  const progress = el('progress');
  progress.hidden = !(state?.busy && state.action === 'write');
  if (state?.progress?.total > 0) {
    progress.max = state.progress.total;
    progress.value = state.progress.index;
  } else {
    progress.removeAttribute('value');
  }
}

async function submit(path, data) {
  version += 1;
  requestPending = true;
  messageOverride = '';
  render();
  try {
    state = await api(path, data);
  } catch (error) {
    messageOverride = error.message;
  } finally {
    version += 1;
    requestPending = false;
    render();
  }
}

function action(name, data = {}) {
  if (motionAllowed()) return submit('/api/action', {action: name, client, ...data});
}

async function refreshPorts() {
  scanningPorts = true;
  render();
  const hint = el('port-hint');
  try {
    const {ports} = await api('/api/ports');
    el('port-options').replaceChildren(...ports.map(port => new Option(port.description, port.name)));
    hint.textContent = ports.length ? '检测到 ' + ports.map(port => port.name).join('、') + '。接入新设备后可刷新。'
      : '未检测到串口。请接入设备后刷新，或手动输入已知的 COM 口。';
  } catch (error) {
    hint.textContent = '无法枚举串口，可以手动输入。';
  } finally {
    scanningPorts = false;
    render();
  }
}

if (portForm) {
  portForm.addEventListener('submit', event => {
    event.preventDefault();
    if (online && !requestPending && !state.busy) {
      submit('/api/ports', {port: el('port-input').value.trim()});
    }
  });
  el('port-refresh').addEventListener('click', refreshPorts);
  refreshPorts();
}

function confirm(title, text, onConfirm) {
  el('confirm-title').textContent = title;
  el('confirm-text').textContent = text;
  confirmBox.returnValue = 'cancel';
  confirmBox.addEventListener('close', () => {
    if (confirmBox.returnValue === 'confirm') onConfirm();
  }, {once: true});
  confirmBox.showModal();
}

for (const group of groups) group.addEventListener('click', () => {
  category = group.dataset.kind;
  render();
});
candidates.addEventListener('click', event => {
  const button = event.target.closest('[data-task]');
  if (!button) return;
  taskId = button.dataset.task;
  render();
});
for (const button of sampleButtons) button.addEventListener('click', () => {
  sampleId = button.dataset.sample;
  render();
});
preview.addEventListener('load', () => { preview.hidden = !preview.dataset.source; });
preview.addEventListener('error', () => { preview.hidden = true; });
el('step').addEventListener('change', render);
el('read').addEventListener('click', () => action('read'));
el('zero').addEventListener('click', () => confirm('设置纸面零点', '确认笔尖正好接触实际纸面。此操作只记录当前高度。', () => action('zero', {confirmed: true})));
el('home').addEventListener('click', () => confirm('机械臂归位', '确认机械臂四周和上方净空。归位会保留已设置的纸面 Z0，滑轨不会靠此按钮寻找端点。', () => action('home', {confirmed: true})));
el('write').addEventListener('click', () => {
  const task = selectedTask();
  if (!task) return;
  const railNote = task.travel ? '请确认从当前位置向右至少留有 ' + task.travel + ' mm。' : '';
  confirm('开始写「' + task.label + '」', '请确认纸张固定、机械臂移动路径净空。' + railNote,
    () => action('write', {task: task.id, confirmed: true}));
});
for (const button of steps) {
  button.addEventListener('click', () => action('jog', {
    axis: button.dataset.axis, delta: Number(button.dataset.direction) * Number(el('step').value),
    speed_level: Number(el('speed').value),
  }));
}

async function stop() {
  messageOverride = '';
  try {
    const result = await api('/api/stop', {});
    if (result.accepted && state?.busy) state.stopping = true;
    messageOverride = result.accepted ? '' : '当前没有可停止的运动。';
  } catch (error) {
    messageOverride = '网页未能确认停止请求送达，请在现场处置。';
  }
  render();
}
for (const button of stopButtons) button.addEventListener('click', stop);

document.addEventListener('keydown', event => {
  if (event.repeat || event.isComposing || event.ctrlKey || event.altKey || event.metaKey || confirmBox.open || el('custom-writing')?.open || el('model-manager')?.open) return;
  if (event.target instanceof Element && (event.target.closest('input, textarea, select') || event.target.isContentEditable)) return;
  if (event.code !== 'Backquote' && !/^[\x60~·｀～]$/u.test(event.key)) return;
  event.preventDefault();
  if (developer.open) developer.close();
  else showDeveloper();
});

if (el('custom-writing')) {
  const dialog = el('custom-writing');
  el('custom-open').addEventListener('click', () => {
    dialog.showModal();
    refreshModels().catch(error => { el('custom-status').textContent = error.message; });
  });
  el('custom-configure').addEventListener('click', () => openModelManager('custom'));
  el('custom-form').addEventListener('submit', async event => {
    event.preventDefault();
    const text = el('custom-text').value.trim();
    const button = event.currentTarget.querySelector('button');
    const status = el('custom-status');
    const image = el('custom-preview');
    const gcode = el('custom-gcode');
    const logPanel = el('custom-log-panel');
    if (!/^[\u4e00-\u9fff]{1,8}$/u.test(text)) {
      status.textContent = '请输入 1 至 8 个汉字，不含空格或标点。';
      return;
    }
    button.disabled = true;
    image.hidden = true;
    gcode.hidden = true;
    logPanel.hidden = true;
    status.textContent = '正在提交模型任务…';
    try {
      const fields = Object.fromEntries(new FormData(event.currentTarget));
      let job = await api('/api/strokes', {...fields, text});
      for (;;) {
        if (job.state === 'done' || job.state === 'error') break;
        status.textContent = job.state === 'queued' ? '排队中…' : '模型正在生成书写轨迹…';
        await new Promise(resolve => setTimeout(resolve, 1500));
        job = await api('/api/strokes/' + job.id);
      }
      const log = await api('/api/strokes/' + job.id + '/log').catch(() => null);
      if (log) {
        el('custom-log').textContent = log.text;
        logPanel.hidden = false;
      }
      if (job.state === 'error') throw new Error(job.error || '生成失败，请查看分析日志。');
      const files = new Set((job.files || []).map(file => file.name));
      if (!files.has('result_depth.png') || !files.has('result.gcode')) {
        throw new Error('模型已结束，但轨迹文件不完整。');
      }
      image.src = '/api/strokes/' + job.id + '/files/result_depth.png';
      image.hidden = false;
      gcode.href = '/api/strokes/' + job.id + '/files/result.gcode';
      gcode.download = `${text}.gcode`;
      gcode.hidden = false;
      const {task} = await api('/api/custom-tasks', {job_id: job.id});
      version += 1;
      state = await api('/api/state?client=' + client);
      category = 'custom';
      taskId = task.id;
      messageOverride = '「' + text + '」轨迹已生成并选中。检查预览后，点击「开始书写」。';
      dialog.close();
      render();
    } catch (error) {
      status.textContent = error.message;
    } finally {
      button.disabled = false;
    }
  });
}

function showDeveloper() {
  developer.showModal();
  updateDiagnostics();
  if (el('model-settings')) {
    refreshStrokeCache();
    refreshModels().catch(error => { el('stroke-status').textContent = error.message; });
  }
}

function openModelManager(from) {
  modelReturn = from;
  if (from === 'custom') el('custom-writing').close();
  if (from === 'developer') developer.close();
  el('model-manager').showModal();
  el('model-manager-status').textContent = '';
  refreshModels().catch(error => { el('model-manager-status').textContent = error.message; });
}

function showCustomModel() {
  const custom = el('add-model-version').value === '__custom__';
  el('add-model-custom-row').hidden = !custom;
  el('add-model-custom').required = custom;
}

function refreshModelVersions(preserve = false) {
  const versionSelect = el('add-model-version');
  const previous = preserve ? versionSelect.value : '';
  const provider = modelProviders.find(item => item.id === el('add-model-provider').value);
  const suggestions = [...(modelVersions[provider?.id] || [])];
  if (provider?.model && !suggestions.some(([id]) => id === provider.model)) {
    suggestions.push([provider.model, '服务商默认 · ' + provider.model]);
  }
  versionSelect.replaceChildren(...suggestions.map(([id, label]) => new Option(
    label + ' · ' + id, id)), new Option('自定义模型 ID…', '__custom__'));
  if ([...versionSelect.options].some(option => option.value === previous)) {
    versionSelect.value = previous;
  }
  const keyInput = el('add-model-form').querySelector('[name="api_key"]');
  keyInput.placeholder = provider?.id === 'routerteam'
    ? 'RouterTeam 对话 API 密钥（不是 rtat_ 平台令牌）'
    : '输入新密钥；已有该服务商密钥可留空';
  showCustomModel();
}

function ensureModelVersionFields() {
  if (el('add-model-version')) return;
  const oldInput = el('add-model-name');
  const row = oldInput?.closest('label');
  if (!row) return;
  const select = document.createElement('select');
  select.id = 'add-model-version';
  select.required = true;
  row.replaceChildren('模型版本', select);
  const customRow = document.createElement('label');
  customRow.id = 'add-model-custom-row';
  customRow.hidden = true;
  const customInput = document.createElement('input');
  customInput.id = 'add-model-custom';
  customInput.maxLength = 128;
  customInput.spellcheck = false;
  customInput.autocomplete = 'off';
  customInput.placeholder = '填写服务商提供的准确模型 ID';
  customRow.append('自定义模型 ID', customInput);
  const hint = document.createElement('p');
  hint.className = 'hint';
  hint.textContent = '保存后会按选定的模型 ID 调用；列表外的版本可选“自定义模型 ID”。';
  row.after(customRow, hint);
}

if (el('model-manager')) {
  ensureModelVersionFields();
  const providerSelect = el('add-model-provider');
  const versionSelect = el('add-model-version');
  const customInput = el('add-model-custom');
  el('header-models').addEventListener('click', () => openModelManager('header'));
  el('model-manager').addEventListener('close', () => {
    const target = modelReturn;
    modelReturn = null;
    if (target === 'custom') el('custom-writing').showModal();
    if (target === 'developer') showDeveloper();
  });
  el('developer-models').addEventListener('click', () => openModelManager('developer'));
  providerSelect.addEventListener('change', () => refreshModelVersions());
  versionSelect.addEventListener('change', showCustomModel);
  el('add-model-form').addEventListener('submit', async event => {
    event.preventDefault();
    const form = event.currentTarget;
    const button = form.querySelector('button');
    const status = el('model-manager-status');
    button.disabled = true;
    try {
      const fields = Object.fromEntries(new FormData(form));
      fields.model = versionSelect.value === '__custom__' ? customInput.value.trim() : versionSelect.value;
      await api('/api/models', {action: 'add', ...fields});
      form.reset();
      await refreshModels();
      status.textContent = '模型已保存。';
      el('add-model-panel').open = false;
    } catch (error) {
      status.textContent = error.message;
    } finally {
      button.disabled = false;
    }
  });
}

async function refreshModels() {
  const [{providers, prompt_providers: promptProviders}, {models}] = await Promise.all([
    api('/api/model-providers'), api('/api/models'),
  ]);
  modelProviders = [...providers, ...promptProviders.filter(
    provider => !providers.some(vision => vision.id === provider.id))];
  const addProvider = el('add-model-provider');
  const previousProvider = addProvider.value;
  addProvider.replaceChildren(...modelProviders.map(provider => {
    const option = document.createElement('option');
    option.value = provider.id;
    option.textContent = provider.label;
    return option;
  }));
  addProvider.value = modelProviders.some(provider => provider.id === previousProvider)
    ? previousProvider : modelProviders[0]?.id || '';
  refreshModelVersions(true);
  for (const id of ['custom-model-list', 'saved-model-list']) {
    const list = el(id);
    if (!models.length) {
      const item = document.createElement('li');
      item.textContent = '暂无已保存模型，请添加模型。';
      list.replaceChildren(item);
      continue;
    }
    list.replaceChildren(...models.map(profile => {
      const item = document.createElement('li');
      const label = document.createElement('span');
      label.textContent = `${profile.provider_label} · 模型 ${profile.model} · 密钥 ${profile.key_hint}`;
      item.append(label);
      if (id === 'saved-model-list' && profile.removable) {
        const remove = document.createElement('button');
        remove.type = 'button';
        remove.textContent = '删除';
        remove.addEventListener('click', async () => {
          remove.disabled = true;
          try {
            await api('/api/models', {action: 'remove', id: profile.id});
            await refreshModels();
            el('model-manager-status').textContent = '模型已删除。';
          } catch (error) {
            el('model-manager-status').textContent = error.message;
            remove.disabled = false;
          }
        });
        item.append(remove);
      }
      return item;
    }));
  }
  for (const select of document.querySelectorAll('[data-vision-model-select]')) {
    const previous = select.value;
    const vision = models.filter(profile => profile.supports_vision);
    select.replaceChildren(...vision.map(profile => new Option(
      `${profile.provider_label} · ${profile.model}`, profile.id)));
    select.value = vision.some(profile => profile.id === previous) ? previous : vision[0]?.id || '';
  }
  for (const select of document.querySelectorAll('[data-prompt-model-select]')) {
    const previous = select.value;
    select.replaceChildren(new Option('内置提示词', 'builtin'),
      new Option('使用书写轨迹模型设计', 'same'),
      ...models.map(profile => new Option(`${profile.provider_label} · ${profile.model}`, profile.id)));
    select.value = models.some(profile => profile.id === previous) || ['builtin', 'same'].includes(previous)
      ? previous : 'builtin';
  }
}

async function refreshStrokeCache() {
  const status = el('stroke-cache-status');
  try {
    const {entries} = await api('/api/strokes/cache');
    status.textContent = entries.length ? `共 ${entries.length} 条缓存记录。` : '当前没有笔画缓存。首次识别成功后会自动保存。';
    el('stroke-cache-list').replaceChildren(...entries.map(entry => {
      const item = document.createElement('li');
      item.textContent = `${entry.text} · ${entry.strokes} 笔`;
      item.title = `${entry.image_hash}/${entry.settings_hash}`;
      return item;
    }));
  } catch (error) {
    status.textContent = '无法读取缓存：' + error.message;
  }
}

if (el('model-settings')) {
  el('stroke-cache-refresh').addEventListener('click', refreshStrokeCache);
  el('stroke-form').addEventListener('submit', async event => {
    event.preventDefault();
    const form = event.currentTarget;
    const button = form.querySelector('button');
    const label = el('stroke-status');
    const image = el('stroke-preview');
    const gcode = el('stroke-gcode');
    const logPanel = el('stroke-log-panel');
    button.disabled = true;
    image.hidden = true;
    gcode.hidden = true;
    logPanel.hidden = true;
    label.textContent = '正在提交笔画分析…';
    try {
      const fields = new FormData(form);
      let job = await api('/api/strokes', {
        char: fields.get('char').trim(), preset_id: fields.get('preset_id') || '',
        vision_model_id: fields.get('vision_model_id'),
        prompt_model_id: fields.get('prompt_model_id'),
      });
      for (;;) {
        if (job.state === 'done' || job.state === 'error') break;
        label.textContent = job.state === 'queued' ? '排队中…' : '正在分析笔画…';
        await new Promise(resolve => setTimeout(resolve, 1500));
        job = await api('/api/strokes/' + job.id);
      }
      const log = await api('/api/strokes/' + job.id + '/log').catch(() => null);
      if (log) {
        el('stroke-log').textContent = log.text;
        logPanel.hidden = false;
      }
      if (job.state === 'error') throw new Error(job.error || '笔画分析失败，请查看日志。');
      const files = new Set((job.files || []).map(file => file.name));
      if (!files.has('result_depth.png')) throw new Error('分析完成，但未生成轨迹图。');
      image.src = '/api/strokes/' + job.id + '/files/result_depth.png';
      image.hidden = false;
      if (files.has('result.gcode')) {
        gcode.href = '/api/strokes/' + job.id + '/files/result.gcode';
        gcode.hidden = false;
      }
      label.textContent = '笔画分析完成' + (job.cache_hit ? '（使用缓存）' : '（本次生成）') + '。';
      refreshStrokeCache();
    } catch (error) {
      label.textContent = error.message;
    } finally {
      button.disabled = false;
    }
  });
}

if (el('model-settings') && new URLSearchParams(location.search).get('developer') === '1') {
  showDeveloper();
  el('model-settings').open = true;
}

async function updateDiagnostics() {
  if (!developer.open) return;
  try {
    const {serial, ...details} = await api('/api/diagnostics');
    const detailsText = JSON.stringify({state: {...state, tasks: undefined}, ...details}, null, 2);
    if (el('debug-details').textContent !== detailsText) el('debug-details').textContent = detailsText;
    const log = el('debug-serial');
    const text = serial.join('\n') || '尚无串口收发记录';
    if (log.textContent !== text) {
      const follow = log.scrollHeight - log.scrollTop - log.clientHeight < 20;
      log.textContent = text;
      if (follow) log.scrollTop = log.scrollHeight;
    }
  } catch (error) {
    el('debug-details').textContent = error.message;
  }
}

async function poll() {
  const requestVersion = version;
  try {
    const updated = await api('/api/state?client=' + client);
    if (requestVersion === version) {
      state = updated;
      if (!online) messageOverride = '';
      online = true;
    }
  } catch (error) {
    if (error.status === 401) {
      location.assign('/login' + (new URLSearchParams(location.search).get('developer') === '1' ? '?next=developer' : ''));
      return;
    }
    if (requestVersion === version) {
      online = false;
      messageOverride = '无法读取控制状态（' + error.message + '）。';
    }
  }
  render();
  updateDiagnostics();
  setTimeout(poll, 1000);
}
poll();
