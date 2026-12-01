(function () {
  const meta = document.querySelector('meta[name=csrf]');
  const CSRF = meta ? meta.content : '';
  async function post(url, data) {
    const r = await fetch(url, {method: 'POST', body: new URLSearchParams(Object.assign({csrf: CSRF}, data))});
    if (!r.ok) throw new Error('request failed');
    return r.json();
  }
  function el(tag, text, cls) { const e = document.createElement(tag); if (text) e.textContent = text; if (cls) e.className = cls; return e; }

  // Khan-style MCQ cards: say why the chosen answer is wrong and why the right one is right
  document.querySelectorAll('.mcq').forEach(card => {
    const opts = [...card.querySelectorAll('.opt')], fb = card.querySelector('.fb');
    const hintBtn = card.querySelector('.hint-btn');
    let busy = false;
    opts.forEach(b => b.addEventListener('click', async () => {
      if (busy || b.disabled) return;
      busy = true;
      let res;
      try { res = await post('/api/attempt', {set_id: card.dataset.set, q: card.dataset.q, choice: b.dataset.i}); }
      catch (e) { fb.replaceChildren(el('p', 'Could not check that answer. Try again.', 'no')); fb.hidden = false; busy = false; return; }
      const i = +b.dataset.i, L = 'ABCD';
      opts.forEach(o => o.disabled = true);
      opts[res.right].classList.add('right');
      fb.replaceChildren(); fb.hidden = false;
      if (res.correct) {
        fb.append(el('p', 'Correct.', 'ok'));
        const n = res.notes[res.right] || res.explanation; if (n) fb.append(el('p', n, 'muted'));
      } else {
        b.classList.add('wrong');
        fb.append(el('p', 'Not quite.', 'no'));
        if (res.notes[i]) fb.append(el('p', 'Why ' + L[i] + " isn't right: " + res.notes[i], 'muted'));
        const rn = res.notes[res.right] || res.explanation;
        if (rn) fb.append(el('p', 'Why ' + L[res.right] + ' is right: ' + rn, 'muted'));
      }
      const again = el('button', 'Try this question again', 'ghost'); again.type = 'button';
      again.addEventListener('click', () => { opts.forEach(o => { o.disabled = false; o.classList.remove('right', 'wrong'); }); fb.hidden = true; busy = false; });
      fb.append(again);
    }));
    if (hintBtn) hintBtn.addEventListener('click', () => { card.querySelector('.hint').hidden = false; hintBtn.hidden = true; });
  });

  // Flashcards: Got it / Not yet (spaced review)
  document.querySelectorAll('.fcard').forEach(card => {
    const saved = card.querySelector('.saved');
    [['.got', '1'], ['.notyet', '0']].forEach(([sel, known]) => card.querySelector(sel).addEventListener('click', async () => {
      try {
        const r = await post('/api/card', {set_id: card.dataset.set, idx: card.dataset.idx, known});
        card.querySelectorAll('.rate button').forEach(x => x.hidden = true);
        saved.textContent = known === '1' ? 'Nice. You will see this again on ' + r.due + '.' : 'No problem. It comes back for review.';
        saved.hidden = false;
      } catch (e) { saved.textContent = 'Could not save. Try again.'; saved.hidden = false; }
    }));
  });

  // Countdown timers (mock exams). When time is up the linked form is submitted.
  document.querySelectorAll('.timer').forEach(t => {
    let s = +t.dataset.secs; const form = t.dataset.form && document.getElementById(t.dataset.form);
    const tick = () => {
      t.textContent = 'Time left: ' + String(Math.floor(s / 60)).padStart(2, '0') + ':' + String(s % 60).padStart(2, '0');
      if (s <= 0) { clearInterval(iv); t.textContent = 'Time is up'; if (form) form.submit(); }
      s--;
    };
    const iv = setInterval(tick, 1000); tick();
  });
})();
