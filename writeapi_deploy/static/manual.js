(() => {
  const byId = id => document.getElementById(id);
  const panel = document.querySelector('.manual-panel');
  const message = byId('manual-message');
  const buttons = [...panel.querySelectorAll('button')];
  let busy = false;

  const format = value => Number(value).toFixed(3);
  const target = axis => byId(`manual-target-${axis}`);

  function render(state) {
    byId('manual-x').textContent = format(state.position.x);
    byId('manual-y').textContent = format(state.position.y);
    byId('manual-z').textContent = format(state.position.z);
    byId('manual-work-z').textContent = state.work_z === null ? '未设零点' : format(state.work_z);
    byId('manual-speed').value = state.feedrate;
    byId('manual-step').value = state.step_mm;
    if (document.activeElement !== target('x')) target('x').value = state.position.x;
    if (document.activeElement !== target('y')) target('y').value = state.position.y;
    if (document.activeElement !== target('z')) target('z').value = state.work_z ?? '';
    const active = state.work_zero_device_z !== null;
    const saved = state.saved_zero_device_z !== null;
    byId('manual-zero-info').textContent = active
      ? `工作零点：设备 Z=${format(state.work_zero_device_z)} mm；当前工作 Z=${format(state.work_z)} mm`
      : saved ? `工作零点未激活；已保存设备 Z=${format(state.saved_zero_device_z)} mm，可手动加载。`
        : '工作零点：未设置。先点动 Z，再将当前位置设为工作 Z=0。';
    byId('manual-load-zero').disabled = busy || !saved || active;
    byId('manual-clear-zero').disabled = busy || !saved;
    byId('manual-goto').disabled = busy || !active;
    panel.querySelector('[data-axis="z"]').disabled = busy || !active;
  }

  async function call(action, body = {}) {
    if (busy) return;
    busy = true;
    buttons.forEach(button => { button.disabled = true; });
    message.textContent = action ? '正在更新仿真坐标…' : '正在读取仿真状态…';
    message.dataset.state = 'busy';
    try {
      const response = await fetch('/api/manual', action ? {
        method: 'POST',
        headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({action, ...body}),
      } : {cache: 'no-store'});
      const data = await response.json();
      if (!response.ok) throw new Error(data.error || `HTTP ${response.status}`);
      busy = false;
      buttons.forEach(button => { button.disabled = false; });
      render(data);
      message.textContent = action ? '仿真状态已更新，未发送串口指令。' : '仿真状态已读取。';
      message.dataset.state = 'ok';
    } catch (error) {
      busy = false;
      buttons.forEach(button => { button.disabled = false; });
      message.textContent = `操作失败：${error.message}`;
      message.dataset.state = 'error';
    }
  }

  byId('manual-settings').addEventListener('submit', event => {
    event.preventDefault();
    call('settings', {feedrate: byId('manual-speed').value, step_mm: byId('manual-step').value});
  });
  panel.querySelectorAll('[data-jog-axis]').forEach(button => button.addEventListener('click', () =>
    call('jog', {axis: button.dataset.jogAxis, direction: Number(button.dataset.jogDirection)})));
  panel.querySelectorAll('[data-axis]').forEach(button => button.addEventListener('click', () =>
    call('axis', {axis: button.dataset.axis, value: target(button.dataset.axis).value})));
  byId('manual-goto').addEventListener('click', () => call('goto', {
    x: target('x').value, y: target('y').value, work_z: target('z').value,
  }));
  byId('manual-zero').addEventListener('click', () => call('zero-z'));
  byId('manual-load-zero').addEventListener('click', () => call('load-zero'));
  byId('manual-clear-zero').addEventListener('click', () => call('clear-zero'));
  byId('manual-home').addEventListener('click', () => call('home'));
  byId('manual-refresh').addEventListener('click', () => call(null));
  call(null);
})();
