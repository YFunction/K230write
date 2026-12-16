const el = id => document.getElementById(id);
const developer = el('developer');
const words = [...document.querySelectorAll('.word')];
const upload = el('upload');
const keys = el('keys');
const refreshButton = el('refresh-cache');
const result = document.querySelector('.result');
const resultImage = el('result-image');
const wait = milliseconds => new Promise(resolve => setTimeout(resolve, milliseconds));
const states = {queued: '排队中', running: '生成中', done: '已完成', error: '失败'};
const artifacts = {
  'input.png': '原图', 'user_prompt.txt': '用户提示词', 'result_prompt.txt': '实际提示词',
  'result.json': '关键点 JSON', 'result_raw.png': '原始关键点', 'result_smooth.png': '插值轨迹',
  'result_path.png': 'GCode 路径', 'result_depth.png': '深度与笔顺', 'result.gcode': 'GCode',
  'result_compare.png': '原图与重建对比', 'process.log': '日志文件',
};
let busy = false;
let source = '';
let job = null;
let displayedFiles = '';
let diagnosticsRequest = 0;

function node(tag, text) {
  const item = document.createElement(tag);
  item.textContent = text;
  return item;
}

async function json(url, options = {}) {
  const response = await fetch(url, {cache: 'no-store', ...options});
  const data = response.headers.get('content-type')?.includes('application/json')
    ? await response.json() : {};
  if (!response.ok) throw new Error(data.error || `HTTP ${response.status}`);
  return data;
}

function toggleDeveloper() {
  if (developer.open) {
    developer.close();
    return;
  }
  developer.showModal();
  refreshDiagnostics();
  showJob();
  refreshLog();
}

document.addEventListener('keydown', event => {
  if (event.repeat || event.isComposing || event.ctrlKey || event.altKey || event.metaKey) return;
  if (event.target instanceof Element && (event.target.closest('input, textarea, select') || event.target.isContentEditable)) return;
  if (event.code === 'Backquote' || /^[`~·｀～]$/u.test(event.key)) {
    event.preventDefault();
    toggleDeveloper();
  }
});
el('developer-close').addEventListener('click', () => developer.close());
refreshButton.addEventListener('click', refreshDiagnostics);

function showKeyStatus(status) {
  for (const name of ['micuapi', 'deepseek']) {
    el(`${name}-status`).textContent = status ? (status[name] ? '已配置' : '未配置') : '状态不可读';
  }
}

async function refreshDiagnostics() {
  const requestId = ++diagnosticsRequest;
  refreshButton.disabled = true;
  try {
    const data = await json('/api/showcase/diagnostics');
    if (requestId !== diagnosticsRequest) return;
    el('environment').textContent = `${data.platform} · Python ${data.python} · ${data.provider}/${data.model} · 提示词 ${data.prompt_provider}`;
    showKeyStatus(data.keys);
    const cache = data.cache;
    const invalid = cache.invalid_count ? ` · ${cache.invalid_count} 条无效记录` : '';
    el('cache-summary').textContent = cache.entries.length
      ? `${cache.entries.length} 条记录 · ${cache.glyphs.length} 个不同汉字 · ${(cache.bytes / 1024).toFixed(1)} KB${invalid}`
      : `当前无有效缓存。首次成功识别后会自动保存关键点。${invalid}`;
    const glyphs = el('cached-glyphs');
    glyphs.textContent = cache.glyphs.join('　');
    glyphs.hidden = !cache.glyphs.length;
    el('preset-status').replaceChildren(...data.presets.map(item => {
      const row = node('li', `${item.text} · ${item.cache_hit ? '可命中' : '未缓存'}`);
      row.dataset.hit = item.cache_hit;
      row.title = `图片 ${item.image_sha256}\n设置 ${item.settings_hash}`;
      return row;
    }));
    el('cache-details').hidden = !cache.entries.length;
    el('cache-list').replaceChildren(...cache.entries.map(entry => {
      const row = node('li', `${entry.text || '未标注字名'} · ${entry.stroke_count} 笔 · ${new Date(entry.updated_at * 1000).toLocaleString()}`);
      row.append(node('code', `${entry.image_sha256}/${entry.settings_hash}`));
      return row;
    }));
  } catch (error) {
    if (requestId === diagnosticsRequest) el('cache-summary').textContent = `暂时无法读取缓存：${error.message}`;
  } finally {
    if (requestId === diagnosticsRequest) refreshButton.disabled = false;
  }
}

keys.addEventListener('submit', async event => {
  event.preventDefault();
  const values = Object.fromEntries([...new FormData(keys)].map(([name, value]) => [name, value.trim()])
    .filter(([, value]) => value));
  const message = el('key-message');
  if (!Object.keys(values).length) {
    message.textContent = '请输入至少一项新密钥。';
    return;
  }
  const button = keys.querySelector('button');
  button.disabled = true;
  try {
    showKeyStatus(await json('/api/model-keys', {
      method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(values),
    }));
    keys.reset();
    message.textContent = '已保存。';
  } catch (error) {
    message.textContent = error.message;
  } finally {
    button.disabled = false;
  }
});

function setStatus(message, kind = '') {
  result.hidden = false;
  el('status').textContent = message;
  el('status').dataset.kind = kind;
}

function setBusy(value) {
  busy = value;
  for (const word of words) word.disabled = value;
  upload.querySelector('button').disabled = value;
}

function showJob() {
  if (!developer.open) return;
  el('debug-state').textContent = job ? `${source} · ${states[job.state] || job.state}${job.error ? ` · ${job.error}` : ''}`
    : busy ? `${source} · 正在提交` : source ? el('status').textContent : '从候选词或测试图片开始一项任务。';
  const summary = el('job-details');
  summary.hidden = !job;
  const metadata = job?.result || {};
  const date = value => value ? new Date(value * 1000).toLocaleString() : null;
  const time = job?.started_at ? ((job.finished_at || Date.now() / 1000) - job.started_at).toFixed(1) + ' s' : null;
  const details = job ? {
    '任务 ID': job.id, '提交时间': date(job.queued_at), '开始时间': date(job.started_at),
    '完成时间': date(job.finished_at), '运行耗时': time,
    '书体': job.script, '坐标': job.gcode, '步长': job.step_mm,
    '关键点缓存': job.cache_hit == null ? null : (job.cache_hit ? '命中' : '首次计算'),
    '结果模型': metadata.model, '原图尺寸': metadata.image_width ? `${metadata.image_width} × ${metadata.image_height}` : null,
    '笔画数': metadata.total_strokes, '置信度': metadata.analysis_confidence,
    '提示词来源': metadata.prompt_source, '原图 SHA-256': metadata.source_image_sha256,
  } : {};
  summary.replaceChildren(...Object.entries(details).filter(([, value]) => value != null)
    .flatMap(([label, value]) => [node('dt', label), node('dd', value)]));
  el('log-panel').hidden = !(job?.files || []).some(file => file.name === 'process.log');

  const files = job?.files || [];
  const signature = files.map(file => file.url).join(' ');
  if (signature === displayedFiles) return;
  displayedFiles = signature;
  const previews = el('job-previews');
  previews.hidden = !files.some(file => file.name.endsWith('.png'));
  previews.replaceChildren(...files.filter(file => file.name.endsWith('.png')).map(file => {
    const figure = document.createElement('figure');
    const image = document.createElement('img');
    image.alt = artifacts[file.name];
    image.loading = 'lazy';
    image.src = file.url;
    figure.append(image, node('figcaption', artifacts[file.name]));
    return figure;
  }));
  el('job-files').replaceChildren(...files.map(file => {
    const item = document.createElement('li');
    const link = node('a', artifacts[file.name] || file.name);
    link.href = file.url;
    link.target = '_blank';
    link.rel = 'noopener';
    item.append(link);
    return item;
  }));
}

async function refreshLog() {
  if (!developer.open || el('log-panel').hidden || !job) return;
  const id = job.id;
  const output = el('job-log');
  try {
    const data = await json(`/api/jobs/${id}/log`);
    if (job?.id !== id) return;
    const follow = output.scrollHeight - output.scrollTop - output.clientHeight < 20;
    const text = (data.truncated ? '仅显示最新日志\n' : '') + data.text;
    if (output.textContent !== text) output.textContent = text;
    if (follow) output.scrollTop = output.scrollHeight;
  } catch (error) {
    if (job?.id === id) output.textContent = `暂时无法读取日志：${error.message}`;
  }
}

async function track(id) {
  while (true) {
    try {
      job = await json(`/api/jobs/${id}`);
    } catch (error) {
      setStatus(`暂时无法读取任务，正在重试（${error.message}）`);
      await wait(1500);
      continue;
    }
    showJob();
    refreshLog();
    if (job.state === 'done') {
      const depth = job.files.find(file => file.name === 'result_depth.png');
      if (!depth) throw new Error('任务已完成，但缺少轨迹图片。');
      resultImage.src = depth.url;
      await resultImage.decode();
      resultImage.hidden = false;
      setStatus('');
      return;
    }
    if (job.state === 'error') {
      const log = await json(`/api/jobs/${id}/log`).catch(() => ({}));
      if (/请设置环境变量 MICUAPI_API_KEY/.test(log.text || '')) {
        throw new Error('此图片尚未缓存。按 ` 键打开开发者模式，配置 MicuAPI 密钥后重试。');
      }
      throw new Error('生成失败。按 ` 键查看任务日志。');
    }
    setStatus(job.state === 'queued' ? '排队中…' : '生成轨迹中…');
    await wait(1000);
  }
}

async function submit(body, label) {
  if (busy) return;
  setBusy(true);
  source = label;
  job = null;
  el('job-log').textContent = '';
  resultImage.hidden = true;
  resultImage.removeAttribute('src');
  setStatus('准备轨迹…');
  showJob();
  try {
    job = await json('/api/jobs', {method: 'POST', body});
    await track(job.id);
  } catch (error) {
    setStatus(error.message, 'error');
  } finally {
    setBusy(false);
    showJob();
    if (developer.open) {
      refreshDiagnostics();
      refreshLog();
    }
  }
}

for (const word of words) {
  word.addEventListener('click', () => {
    for (const item of words) item.setAttribute('aria-pressed', String(item === word));
    const body = new FormData();
    body.set('input_mode', 'preset');
    body.set('preset_id', word.dataset.preset);
    submit(body, word.textContent);
  });
}

upload.addEventListener('submit', event => {
  event.preventDefault();
  if (busy) return;
  const body = new FormData(upload);
  const image = body.get('image');
  for (const word of words) word.setAttribute('aria-pressed', 'false');
  body.set('input_mode', 'upload');
  submit(body, image.name);
});
