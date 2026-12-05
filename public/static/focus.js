(function () {
  const $ = id => document.getElementById(id);
  const CSRF = $('fm').dataset.csrf;
  const KEY = 'myspace.focus.v1';
  const defaults = {mode: 'pomo', focus: 25, short: 5, long: 15, rounds: 4, ring: 'bell', vol: 70, auto: true};
  let S = Object.assign({}, defaults);
  try { Object.assign(S, JSON.parse(localStorage.getItem(KEY) || '{}')); } catch (e) {}
  const save = () => { try { localStorage.setItem(KEY, JSON.stringify(S)); } catch (e) {} };

  let phase = 'focus', round = 1, left = S.focus * 60, endAt = null, iv = null, ctx = null;
  const len = p => (p === 'focus' ? S.focus : p === 'short' ? S.short : S.long) * 60;
  const fmt = s => String(Math.floor(s / 60)).padStart(2, '0') + ':' + String(s % 60).padStart(2, '0');

  function paint() {
    $('clock').textContent = fmt(left);
    $('phase').textContent = phase === 'focus' ? 'Focus round ' + round : (phase === 'short' ? 'Short break' : 'Long break');
    document.title = fmt(left) + ' · Focus';
    $('go').textContent = iv ? 'Pause' : 'Start';
    $('m-pomo').className = S.mode === 'pomo' ? '' : 'ghost';
    $('m-custom').className = S.mode === 'custom' ? '' : 'ghost';
  }

  function ring(name, vol) {
    if (name === 'silent') return;
    ctx = ctx || new (window.AudioContext || window.webkitAudioContext)();
    if (ctx.state === 'suspended') ctx.resume();
    const seqs = {bell: [[880, 0, 1.4, 'sine'], [1320, 0.02, 1.1, 'sine']],
      chime: [[784, 0, 0.5, 'sine'], [988, 0.28, 0.5, 'sine'], [1319, 0.56, 0.9, 'sine']],
      beep: [[1000, 0, 0.15, 'square'], [1000, 0.28, 0.15, 'square'], [1000, 0.56, 0.15, 'square']],
      birds: [[2200, 0, 0.12, 'sine'], [2700, 0.16, 0.12, 'sine'], [2400, 0.32, 0.12, 'sine'], [3000, 0.5, 0.2, 'sine']]};
    (seqs[name] || seqs.bell).forEach(([f, at, dur, type]) => {
      const o = ctx.createOscillator(), g = ctx.createGain(), t = ctx.currentTime + at;
      o.type = type; o.frequency.value = f;
      g.gain.setValueAtTime(0.0001, t); g.gain.exponentialRampToValueAtTime(Math.max(vol / 100, 0.0002) * 0.5, t + 0.02);
      g.gain.exponentialRampToValueAtTime(0.0001, t + dur);
      o.connect(g); g.connect(ctx.destination); o.start(t); o.stop(t + dur + 0.05);
    });
  }

  function logFocus() {
    fetch('/api/focus', {method: 'POST', body: new URLSearchParams({csrf: CSRF, minutes: S.focus, task: $('task').value})}).catch(() => {});
  }

  function stop() { clearInterval(iv); iv = null; }
  function begin() { endAt = Date.now() + left * 1000; iv = setInterval(tick, 250); paint(); }

  function next() {
    if (phase === 'focus') {
      logFocus();
      phase = (S.mode === 'pomo' && round % S.rounds === 0) ? 'long' : 'short';
    } else { phase = 'focus'; round += 1; }
    left = len(phase);
  }

  function tick() {
    left = Math.max(0, Math.round((endAt - Date.now()) / 1000));
    if (left <= 0) {
      stop(); ring(S.ring, S.vol); next();
      if (S.auto) begin(); else paint();
    } else paint();
  }

  $('go').addEventListener('click', () => { ctx = ctx || new (window.AudioContext || window.webkitAudioContext)(); if (iv) { stop(); paint(); } else begin(); });
  $('skip').addEventListener('click', () => { const was = !!iv; stop(); next(); if (was) begin(); else paint(); });
  $('reset').addEventListener('click', () => { stop(); phase = 'focus'; round = 1; left = len('focus'); paint(); });
  $('m-pomo').addEventListener('click', () => { S.mode = 'pomo'; save(); $('reset').click(); });
  $('m-custom').addEventListener('click', () => { S.mode = 'custom'; save(); $('reset').click(); });
  $('preview').addEventListener('click', () => ring($('s-ring').value, +$('s-vol').value));

  const fields = {focus: 's-focus', short: 's-short', long: 's-long', rounds: 's-rounds', ring: 's-ring', vol: 's-vol', auto: 's-auto'};
  Object.entries(fields).forEach(([k, id]) => {
    const e = $(id);
    if (e.type === 'checkbox') e.checked = !!S[k]; else e.value = S[k];
    e.addEventListener('change', () => {
      S[k] = e.type === 'checkbox' ? e.checked : (e.type === 'number' || e.type === 'range' ? Math.max(+e.min || 0, Math.min(+e.value || +e.min || 1, +e.max || 999)) : e.value);
      save();
      if (!iv && ['focus', 'short', 'long'].includes(k)) { left = len(phase); paint(); }
    });
  });
  left = len('focus'); paint();
})();
