"""The web page the daemon serves at "/": a fallback front end with the same controls as the window."""

PAGE = r"""<!doctype html>
<html lang="ru">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>SPARTACUS</title>
<style>
 :root{color-scheme:dark light;--bg:#111;--card:#1c1c1e;--fg:#ececec;--dim:#9a9a9f;--line:#333;--accent:#3cbcff;--on-accent:#06202e}
 @media (prefers-color-scheme:light){:root{--bg:#f4f4f5;--card:#fff;--fg:#1b1b1d;--dim:#66666c;--line:#d4d4d8;--on-accent:#fff}}
 *{box-sizing:border-box}
 body{margin:0;background:var(--bg);color:var(--fg);font:15px system-ui,sans-serif}
 main{max-width:460px;margin:0 auto;padding:16px}
 header{display:flex;align-items:center;justify-content:space-between;gap:12px;margin-bottom:12px}
 h1{font-size:1.15em;margin:0} #state{color:var(--dim);font-size:.95em;text-align:right}
 .card{background:var(--card);border:1px solid var(--line);border-radius:14px;padding:14px;margin-bottom:12px}
 #framebox{position:relative;aspect-ratio:1;background:#000;border-radius:10px;overflow:hidden}
 #frame{width:100%;height:100%;display:block}
 #note{position:absolute;inset:0;display:flex;align-items:center;justify-content:center;color:var(--dim);text-align:center;padding:20px}
 .modes{display:flex;gap:8px;flex-wrap:wrap} .modes button{flex:1 1 40%}
 button,input,select,textarea{font:inherit;color:inherit}
 button{background:var(--card);border:1px solid var(--line);border-radius:9px;padding:.5em .8em;cursor:pointer}
 button:hover{border-color:var(--accent)} button.on{background:var(--accent);border-color:var(--accent);color:var(--on-accent)}
 .row{display:flex;flex-wrap:wrap;gap:10px;align-items:center;margin-top:12px}
 input[type=number]{width:6.5em;background:var(--bg);border:1px solid var(--line);border-radius:8px;padding:.3em .5em;color:inherit}
 input[type=checkbox]{accent-color:var(--accent);width:1.05em;height:1.05em;vertical-align:-.15em}
 input[type=text],textarea,select{background:var(--bg);border:1px solid var(--line);border-radius:8px;padding:.45em .6em}
 input[type=text],textarea{width:100%} select{width:auto}
 textarea{height:7em;resize:vertical;margin-top:8px}
 #banner{background:#5a1f1f;color:#ffd9d9;border-radius:10px;padding:10px 14px;margin-bottom:12px}
 .dim{color:var(--dim)} .alert{background:#5a1f1f;color:#ffd9d9;border-radius:10px;padding:8px 12px;margin-top:8px}
 .channel{display:grid;grid-template-columns:1fr auto auto;gap:6px 10px;align-items:center;margin-top:10px;padding-top:10px;border-top:1px solid var(--line)}
 .channel .curve{grid-column:1/-1}
 [hidden]{display:none!important} label{user-select:none}
</style>
</head>
<body>
<main>
 <header><h1>SPARTACUS</h1><span id="state">…</span></header>
 <div id="banner" hidden></div>

 <div class="card"><div id="framebox"><img id="frame" alt="Кадр, который уходит на экран"><div id="note"></div></div></div>

 <div class="card">
  <div class="modes">
   <button data-mode="dashboard">Монитор</button><button data-mode="picture">Картинка</button>
   <button data-mode="text">Текст</button><button data-mode="zen">Страница устройства</button>
  </div>
  <div class="row" id="dashboard" hidden>
   <label>Обновление раз в <input id="interval" type="number" min="0.2" max="60" step="0.5"> с</label>
   <label>Качество <input id="quality" type="number" min="30" max="100"> %</label>
   <label>Видеокарта <select id="gpu-card"><option value="auto">Автоматически</option></select></label>
  </div>
  <div class="row" id="picture" hidden>
   <input id="file" type="file" accept="image/*">
   <select id="fit"><option value="contain">Вписать</option><option value="cover">Заполнить</option><option value="stretch">Растянуть</option></select>
  </div>
  <div id="text" hidden>
   <input id="title" type="text" placeholder="Заголовок (необязательно)">
   <textarea id="lines" placeholder="Каждая строка — отдельная строка на экране"></textarea>
   <div class="row"><label>Размер шрифта <input id="size" type="number" min="12" max="80"></label><button id="showtext">Показать</button></div>
  </div>
  <div class="row" id="zen" hidden>
   <label><input id="sensors" type="checkbox"> Передавать показания системы (температура, загрузка, память)</label>
  </div>
 </div>

 <div class="card" id="cooling" hidden>
  <div class="row" style="margin-top:0">
   <label><input id="cooling-on" type="checkbox"> Управлять охлаждением</label>
   <span id="cooling-state" class="dim"></span>
  </div>
  <div id="cooling-alert" class="alert" hidden></div>
  <div class="row"><span id="cooling-readings" class="dim"></span></div>
  <div class="row presets">
   <button data-preset="max">Всегда максимум</button><button data-preset="quiet">Тише</button><button data-preset="monitor">Как у монитора</button>
  </div>
  <div id="channels"></div>
  <div class="row">
   <label>Предупреждение при <input id="warn" type="number" min="50" max="100"> °C</label>
   <label>Тревога при <input id="emergency" type="number" min="60" max="100"> °C</label>
   <label>Помпа ниже <input id="pumpmin" type="number" min="0" max="5000" step="50"> об/мин</label>
  </div>
 </div>

 <div class="card"><div class="row" style="margin-top:0">
   <label>Поворот <select id="rotate"><option value="0">Нет</option><option value="90">90° по часовой</option><option value="180">180°</option><option value="270">270° по часовой</option></select></label>
   <label id="autostart-label"><input id="autostart" type="checkbox"> Запускать при входе в систему</label>
   <button id="restart">Перезапустить службу</button>
 </div></div>
</main>
<script>
const $ = id => document.getElementById(id);
const PANES = ['dashboard', 'picture', 'text', 'zen'];
const CHANNELS = [['pump', 'Помпа'], ['aio', 'Вентиляторы AIO'], ['ext1', 'EXT1'], ['ext2', 'EXT2']];
let seen = -1;            // frame number currently shown
let formAt = 0;           // when the form fields were last synced
let cooling = null;       // the last answer of /api/cooling
let gpuCards = '';        // PCI addresses of the last card list shown in the picker

async function api(path, body, raw) {
  const init = raw ? {method: 'POST', body}
                   : body === undefined ? {} : {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(body)};
  const r = await fetch(path, init);
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(data.error || ('HTTP ' + r.status));
  return data;
}

async function report(action) {
  try { await action; formAt = 0; await refresh(); }
  catch (e) { $('banner').textContent = e.message; $('banner').hidden = false; }
}

function showPane(mode) {
  const pane = mode === 'sensors' ? 'zen' : mode;
  for (const name of PANES) $(name).hidden = name !== pane;
  document.querySelectorAll('.modes button').forEach(b => b.classList.toggle('on', b.dataset.mode === pane));
}

function syncForm(s, mode) {
  const set = (el, value) => { if (document.activeElement !== el) el.value = value; };
  set($('interval'), s.interval); set($('quality'), s.quality); set($('fit'), s.fit);
  set($('rotate'), s.rotate); set($('size'), s.text.size);
  set($('title'), s.text.title); set($('lines'), s.text.lines.join('\n'));
  set($('gpu-card'), s.gpu_card);
  $('sensors').checked = mode === 'sensors';
  $('autostart-label').hidden = !s.service.installed;
  $('autostart').checked = !!s.service.enabled;
  $('restart').hidden = !s.service.installed;
}

function coolingState(s, monitor) {
  const STATES = {ok: 'Хаб под управлением. Помпа не опускается ниже 40 %',
                  busy: 'Хаб занят другой программой. Пока она работает, управлять отсюда нельзя',
                  'no-hub': 'Хаб не подключён: проверьте USB-кабель хаба',
                  error: 'Не вышло обменяться с хабом; попытки продолжаются'};
  if (!s) return 'Этому фоновому процессу нужна перезагрузка: в нём ещё нет управления охлаждением';
  if (!s.enabled) return monitor ? 'Выключено: хабом управляет старый монитор охлаждения. Включение отключит его'
                                 : 'Выключено: хаб сервис не трогает';
  return STATES[s.state] || '';
}

function coolingReadings(s) {
  if (!s) return '';
  const live = s.state === 'ok', parts = [];
  if (s.tctl !== undefined && s.tctl !== null) parts.push('Процессор ' + Math.round(s.tctl) + ' °C');
  if (live) {
    parts.push('помпа ' + s.pump + ' об/мин · ' + s.duties.pump + ' %');
    parts.push(CHANNELS.slice(1).map(([id, name]) => name + ' ' + s[id]).join(' · ') + ' об/мин');
  } else if (s.monitor && s.monitor.pump !== undefined) {
    parts.push('помпа ' + s.monitor.pump + ' об/мин · по данным старого монитора');
  }
  return parts.join(' · ');
}

function buildChannels() {
  $('channels').innerHTML = CHANNELS.map(([id, name]) => `
    <div class="channel">
      <span>${name}</span>
      <select id="mode-${id}"><option value="fixed">Фиксированно</option><option value="curve">По кривой</option></select>
      <input type="number" id="duty-${id}" min="${id === 'pump' ? 40 : 0}" max="100"> <span hidden></span>
      <input type="text" class="curve" id="curve-${id}" placeholder="°C:% , °C:% , …" title="Точки кривой: температура:мощность">
    </div>`).join('');
  for (const [id] of CHANNELS) {
    $('mode-' + id).onchange = () => report(api('/api/cooling', {channels: {[id]: {mode: $('mode-' + id).value}}}));
    $('duty-' + id).onchange = () => report(api('/api/cooling', {channels: {[id]: {mode: 'fixed', duty: parseInt($('duty-' + id).value)}}}));
    $('curve-' + id).onchange = () => {
      const pairs = $('curve-' + id).value.split(/[,;\s]+/).filter(Boolean).map(p => p.split(/[:=]/).map(Number));
      if (pairs.length < 2 || pairs.some(p => p.length !== 2 || p.some(isNaN)))
        return report(Promise.reject(new Error('Кривая — это пары «°C:%» через запятую, хотя бы две')));
      report(api('/api/cooling', {channels: {[id]: {curve: pairs}}}));
    };
  }
  document.querySelectorAll('[data-preset]').forEach(b => b.onclick = () => report(api('/api/cooling', {preset: b.dataset.preset})));
  $('cooling-on').onchange = () => report(api('/api/cooling', {enabled: $('cooling-on').checked}));
  $('warn').onchange = () => report(api('/api/cooling', {warn_temp: parseInt($('warn').value)}));
  $('emergency').onchange = () => report(api('/api/cooling', {emergency_temp: parseInt($('emergency').value)}));
  $('pumpmin').onchange = () => report(api('/api/cooling', {pump_min_rpm: parseInt($('pumpmin').value)}));
}

function syncCooling(r, monitor) {
  cooling = r;
  const s = r.status, c = r.settings;
  const set = (el, value) => { if (document.activeElement !== el) el.value = value; };
  $('cooling').hidden = false;
  $('cooling-on').checked = !!s.enabled;
  $('cooling-state').textContent = coolingState(s, monitor);
  $('cooling-alert').textContent = s.alert || ''; $('cooling-alert').hidden = !s.alert;
  $('cooling-readings').textContent = coolingReadings(s);
  document.querySelectorAll('[data-preset]').forEach(b =>
    b.classList.toggle('on', JSON.stringify(r.presets[b.dataset.preset].channels) === JSON.stringify(c.channels)));
  set($('warn'), c.warn_temp); set($('emergency'), c.emergency_temp); set($('pumpmin'), c.pump_min_rpm);
  for (const [id] of CHANNELS) {
    const ch = c.channels[id], duty = $('duty-' + id), curve = $('curve-' + id);
    set($('mode-' + id), ch.mode);
    duty.hidden = ch.mode !== 'fixed'; curve.hidden = ch.mode !== 'curve';
    set(duty, ch.duty); set(curve, ch.curve.map(p => p.join(':')).join(', '));
  }
}

async function refresh() {
  try {
    const s = await api('/api/status');
    $('banner').hidden = true;
    $('state').textContent = (s.connected ? 'Экран подключён' : 'Экран не подключён') + (s.error ? ' · ' + s.error : '');
    if (s.frame) {
      if (s.frames !== seen) { seen = s.frames; $('frame').src = '/api/frame?n=' + s.frames; }
      $('frame').hidden = false; $('note').hidden = true;
    } else {
      seen = -1; $('frame').hidden = true;
      $('note').hidden = false; $('note').textContent = 'Это рисует само устройство';
    }
    showPane(s.mode);
    const cards = (s.gpu_cards || []).map(c => {
      const name = c.name || c.pci;
      return {pci: c.pci, label: name + (c.busy !== undefined ? ' · ' + c.busy + ' %' : '') + (c.temp ? ' · ' + Math.round(c.temp) + ' °C' : '')};
    });
    const ids = cards.map(c => c.pci).join(',');
    if (ids !== gpuCards) {
      gpuCards = ids;
      $('gpu-card').innerHTML = '<option value="auto">Автоматически</option>' +
        cards.map(c => `<option value="${c.pci}">${c.label}</option>`).join('');
      formAt = 0;                                   // re-sync the picker with the saved choice
    }
    if (performance.now() >= formAt) {
      formAt = performance.now() + 3000;
      syncForm({...await api('/api/settings'), service: s.service}, s.mode);
      try { syncCooling(await api('/api/cooling'), s.service.monitor); }
      catch (e) { $('cooling').hidden = true; }             // a daemon from before there was cooling
    }
  } catch (e) {
    $('state').textContent = 'Служба не запущена';
    $('banner').textContent = 'Фоновый процесс не отвечает. Команда в терминале: systemctl --user start spartacus-dashboard';
    $('banner').hidden = false;
  }
}

document.querySelectorAll('.modes button').forEach(b => b.onclick = () => report(api('/api/mode', {mode: b.dataset.mode})));
$('sensors').onchange = () => report(api('/api/mode', {mode: $('sensors').checked ? 'sensors' : 'zen'}));
$('interval').onchange = () => report(api('/api/settings', {interval: parseFloat($('interval').value)}));
$('quality').onchange = () => report(api('/api/settings', {quality: parseInt($('quality').value)}));
$('gpu-card').onchange = () => report(api('/api/settings', {gpu_card: $('gpu-card').value}));
$('fit').onchange = () => report(api('/api/settings', {fit: $('fit').value}));
$('rotate').onchange = () => report(api('/api/settings', {rotate: parseInt($('rotate').value)}));
$('autostart').onchange = () => report(api('/api/autostart', {enabled: $('autostart').checked}));
$('restart').onclick = () => report(api('/api/restart', {}));
$('showtext').onclick = () => report(api('/api/text', {
  title: $('title').value, lines: $('lines').value.split('\n'), size: parseInt($('size').value)
}));
$('file').onchange = () => {
  const file = $('file').files[0];
  if (file) report(api('/frame?fit=' + $('fit').value, file, true));
};
buildChannels();
refresh();
setInterval(refresh, 1000);
</script>
</body>
</html>"""
