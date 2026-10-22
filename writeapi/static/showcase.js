const $ = (id) => document.getElementById(id);
const presets = JSON.parse($('preset-data').textContent);
const tabs = {preset: $('preset-tab'), upload: $('upload-tab')};
const panes = {preset: $('preset-pane'), upload: $('upload-pane')};
const input = $('upload-input');
const button = $('analyze-button');
const presetButton = $('preset-analyze-button');
const keyDialog = $('key-dialog');
const keyForm = $('key-form');
let mode = 'preset';
let selectedPreset = presets[0];
let selectedFile = null;
let previewUrl = null;
let activeJob = null;

function showKeyStatus(status) {
  for (const name of ['micuapi', 'deepseek']) {
    const badge = $(`${name}-status`);
    badge.textContent = status[name] ? '已配置' : '未配置';
    badge.dataset.configured = String(Boolean(status[name]));
  }
  $('key-indicator').classList.toggle('configured', Boolean(status.micuapi));
}

async function openKeySettings() {
  $('key-message').textContent = '';
  keyForm.reset();
  keyDialog.showModal();
  try {
    const response = await fetch('/api/model-keys', {cache: 'no-store'});
    if (!response.ok) throw new Error('无法读取密钥状态');
    showKeyStatus(await response.json());
  } catch (error) {
    $('key-message').textContent = error.message;
    $('key-message').dataset.kind = 'error';
  }
}

$('key-settings-button').addEventListener('click', openKeySettings);
$('inline-key-settings').addEventListener('click', openKeySettings);
$('key-close').addEventListener('click', () => keyDialog.close());
keyForm.addEventListener('submit', async event => {
  event.preventDefault();
  const values = {};
  for (const name of ['micuapi', 'deepseek']) {
    const value = keyForm.elements[name].value.trim();
    if (value) values[name] = value;
  }
  if (!Object.keys(values).length) {
    $('key-message').textContent = '请输入至少一项新密钥。';
    $('key-message').dataset.kind = 'error';
    return;
  }
  const save = $('key-save');
  save.disabled = true;
  $('key-message').textContent = '正在保存…';
  $('key-message').dataset.kind = '';
  try {
    const response = await fetch('/api/model-keys', {
      method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(values),
    });
    const data = await response.json();
    if (!response.ok) throw new Error(data.error || '保存失败');
    keyForm.reset();
    showKeyStatus(data);
    $('key-message').textContent = '已保存。下一次分析任务会使用新密钥。';
    $('key-message').dataset.kind = 'done';
  } catch (error) {
    $('key-message').textContent = error.message;
    $('key-message').dataset.kind = 'error';
  } finally {
    save.disabled = false;
  }
});

function setStatus(message, kind = '') {
  $('status').textContent = message;
  $('status').dataset.kind = kind;
}

function setProgress(state) {
  const labels = {
    idle: ['等待开始', '未运行'], queued: ['任务已提交', '排队中'],
    running: ['模型 pipeline 正在运行', '处理中'], done: ['结果已生成', '已完成'],
    error: ['本次运行未完成', '失败'],
  };
  const [label, detail] = labels[state];
  $('progress-label').textContent = label;
  $('progress-state').textContent = detail;
  $('progress-track').dataset.state = state;
  $('progress-track').setAttribute('aria-valuetext', `${label}，${detail}`);
  if (state === 'running') $('progress-track').removeAttribute('aria-valuenow');
  else $('progress-track').setAttribute('aria-valuenow', state === 'done' ? '100' : state === 'queued' ? '10' : '0');
}

function resetResult(subtitle, message) {
  activeJob = null;
  $('result-image').hidden = true;
  $('result-image').removeAttribute('src');
  $('result-empty').hidden = false;
  $('download-link').hidden = true;
  $('result-legend').hidden = true;
  $('result-subtitle').textContent = subtitle;
  setProgress('idle');
  setStatus(message);
  button.disabled = !selectedFile;
  button.textContent = '生成二维笔迹 ↗';
  presetButton.disabled = false;
  presetButton.textContent = '分析这幅成语图片 ↗';
}

function failJob(message) {
  $('result-image').hidden = true;
  $('result-image').removeAttribute('src');
  $('result-empty').hidden = false;
  $('download-link').hidden = true;
  $('result-legend').hidden = true;
  button.disabled = !selectedFile;
  presetButton.disabled = false;
  setProgress('error');
  setStatus(message, 'error');
  activeJob = null;
}

function setMode(next) {
  if (activeJob) return;
  mode = next;
  for (const name of Object.keys(tabs)) {
    const active = name === next;
    tabs[name].classList.toggle('active', active);
    tabs[name].setAttribute('aria-selected', String(active));
    panes[name].hidden = !active;
  }
  resetResult(next === 'upload' ? '等待上传图片' : `${selectedPreset.text} · 等待运行`,
    next === 'upload' ? '选择图片后启动模型 pipeline。' : '当前只有成语输入图片，尚未调用模型。');
}

function showPreset(item) {
  if (activeJob) return;
  selectedPreset = item;
  setMode('preset');
  document.querySelectorAll('.preset-card').forEach(card => {
    const selected = card.dataset.preset === item.id;
    card.classList.toggle('selected', selected);
    card.setAttribute('aria-pressed', String(selected));
  });
  setStatus(`已选择「${item.text}」输入图片。点击分析后才会调用模型。`);
}

function chooseFile(file) {
  if (activeJob) return;
  if (!file) return;
  if (!file.type.startsWith('image/')) {
    setStatus('请选择图片文件。', 'error');
    return;
  }
  if (file.size > 8 * 1024 * 1024) {
    setStatus('图片不能超过 8 MB。', 'error');
    return;
  }
  setMode('upload');
  selectedFile = file;
  button.disabled = false;
  if (previewUrl) URL.revokeObjectURL(previewUrl);
  previewUrl = URL.createObjectURL(file);
  $('upload-preview').src = previewUrl;
  $('upload-preview').hidden = false;
  $('upload-title').textContent = file.name;
  $('result-subtitle').textContent = file.name;
  setStatus('图片已就绪，点击“生成二维笔迹”。');
}

async function watch(jobId) {
  while (activeJob === jobId) {
    try {
      const response = await fetch(`/api/jobs/${jobId}`, {cache: 'no-store'});
      if (!response.ok) throw new Error(`任务状态 ${response.status}`);
      const job = await response.json();
      const depth = (job.files || []).find(file => file.name === 'result_depth.png');
      if (job.state === 'done') {
        if (!depth) {
          failJob('任务已完成，但没有生成二维笔迹图片');
          return;
        }
        const resultImage = $('result-image');
        resultImage.src = `${depth.url}?v=${Date.now()}`;
        try {
          await resultImage.decode();
        } catch (_) {
          failJob('二维笔迹图片无法加载');
          return;
        }
        if (activeJob !== jobId) return;
        resultImage.alt = '模型 pipeline 生成的最终二维轨迹，颜色表示相对下笔深度，数字标在笔画起点';
        resultImage.hidden = false;
        $('result-empty').hidden = true;
        $('result-subtitle').textContent = job.cache_hit
          ? '缓存关键点已重建 · 未重复调用模型' : 'pipeline 完成 · 模型识别结果';
        $('download-link').href = depth.url;
        $('download-link').download = '二维笔迹.png';
        $('download-link').hidden = false;
        $('result-legend').hidden = false;
        button.disabled = false;
        presetButton.disabled = false;
        setProgress('done');
        setStatus(job.cache_hit
          ? '已按图片哈希复用之前模型识别的关键点，并重新生成最终轨迹。'
          : '最终轨迹已由本次模型 pipeline 的结果生成。', 'done');
        activeJob = null;
        return;
      }
      if (job.state === 'error') {
        let message = job.error || '识别失败';
        try {
          const logResponse = await fetch(`/api/jobs/${jobId}/log`, {cache: 'no-store'});
          if (logResponse.ok && /请设置环境变量|API key|api.key/i.test((await logResponse.json()).text)) {
            message = '视觉模型尚未配置 API 密钥，无法分析上传图片。';
          }
        } catch (_) {}
        failJob(message);
        return;
      }
      setProgress(job.state === 'queued' ? 'queued' : 'running');
      setStatus(job.state === 'queued' ? '正在排队…' : '正在分析字迹并生成二维笔迹…', 'busy');
    } catch (error) {
      setStatus(`暂时无法读取任务：${error.message}；正在重试…`, 'error');
    }
    await new Promise(resolve => setTimeout(resolve, 1800));
  }
}

tabs.preset.addEventListener('click', () => showPreset(selectedPreset));
tabs.upload.addEventListener('click', () => setMode('upload'));
document.querySelectorAll('.preset-card').forEach(card => card.addEventListener('click', () => {
  const item = presets.find(preset => preset.id === card.dataset.preset);
  if (item) showPreset(item);
}));
input.addEventListener('change', () => chooseFile(input.files[0]));
const dropZone = $('drop-zone');
dropZone.addEventListener('dragover', event => { event.preventDefault(); dropZone.classList.add('dragover'); });
dropZone.addEventListener('dragleave', () => dropZone.classList.remove('dragover'));
dropZone.addEventListener('drop', event => {
  event.preventDefault();
  dropZone.classList.remove('dragover');
  chooseFile(event.dataTransfer.files[0]);
});
button.addEventListener('click', async () => {
  if (mode !== 'upload' || !selectedFile) return;
  await submitAnalysis();
});
presetButton.addEventListener('click', async () => {
  if (mode !== 'preset') return;
  await submitAnalysis();
});

async function submitAnalysis() {
  if (activeJob) return;
  const sourceName = mode === 'preset' ? selectedPreset.text : selectedFile.name;
  resetResult(`${sourceName} · 正在运行`, '正在提交输入图片…');
  activeJob = 'submitting';
  const body = new FormData();
  body.append('input_mode', mode);
  if (mode === 'preset') body.append('preset_id', selectedPreset.id);
  else body.append('image', selectedFile);
  body.append('script', mode === 'preset' ? 'caoshu' : 'kaishu');
  body.append('gcode', 'cartesian');
  body.append('step_mm', '0.5');
  button.disabled = true;
  presetButton.disabled = true;
  setProgress('queued');
  setStatus('正在提交输入图片…', 'busy');
  try {
    const response = await fetch('/api/jobs', {method: 'POST', body});
    const job = response.headers.get('content-type')?.includes('application/json')
      ? await response.json() : {error: `服务返回 HTTP ${response.status}，请查看服务日志`};
    if (!response.ok) throw new Error(job.error || '任务提交失败');
    activeJob = job.id;
    setProgress(job.state === 'queued' ? 'queued' : 'running');
    watch(job.id);
  } catch (error) {
    activeJob = null;
    button.disabled = !selectedFile;
    presetButton.disabled = false;
    setProgress('error');
    setStatus(error.message, 'error');
  }
}
