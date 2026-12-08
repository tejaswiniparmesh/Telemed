/* TeleMed – shared behaviour: toasts, local times, nav, polling, incoming-call popup */
(() => {
  const csrf = () => document.querySelector('meta[name=csrf]')?.content || '';

  window.TM = {
    csrf,
    async api(url, body) {
      const opt = { headers: { 'X-CSRF-Token': csrf() }, credentials: 'same-origin' };
      if (body !== undefined) {
        opt.method = 'POST';
        opt.headers['Content-Type'] = 'application/json';
        opt.body = JSON.stringify(body);
      }
      try {
        const res = await fetch(url, opt);
        const data = await res.json().catch(() => ({}));
        if (res.status === 401) { location.href = '/'; }
        return { ...data, ok: res.ok && data.ok !== false, http: res.status };
      } catch (e) { return { ok: false, error: 'Network problem. Please check your connection.' }; }
    },
    toast(msg, kind = 'info') {
      const box = document.getElementById('toasts');
      if (!box) return;
      const t = document.createElement('div');
      t.className = 'toast ' + kind;
      t.textContent = msg;
      box.appendChild(t);
      setTimeout(() => { t.classList.add('out'); setTimeout(() => t.remove(), 300); }, 4200);
    },
    // soft two-tone ring using WebAudio (no audio files needed)
    ring: (() => {
      let timer = null, ctx = null;
      const beep = () => {
        try {
          ctx = ctx || new (window.AudioContext || window.webkitAudioContext)();
          [0, 0.28].forEach((d, k) => {
            const o = ctx.createOscillator(), g = ctx.createGain();
            o.frequency.value = k ? 520 : 440; o.type = 'sine';
            g.gain.setValueAtTime(0.0001, ctx.currentTime + d);
            g.gain.exponentialRampToValueAtTime(0.12, ctx.currentTime + d + 0.03);
            g.gain.exponentialRampToValueAtTime(0.0001, ctx.currentTime + d + 0.25);
            o.connect(g).connect(ctx.destination); o.start(ctx.currentTime + d); o.stop(ctx.currentTime + d + 0.27);
          });
        } catch (e) {}
      };
      return { start() { if (!timer) { beep(); timer = setInterval(beep, 2200); } },
               stop() { clearInterval(timer); timer = null; } };
    })(),
  };

  /* ---- local time formatting ---- */
  function formatTimes(root = document) {
    root.querySelectorAll('time.dt').forEach(el => {
      const d = new Date(el.getAttribute('datetime'));
      if (isNaN(d)) return;
      const f = el.dataset.fmt;
      el.textContent = f === 'date'
        ? d.toLocaleDateString(undefined, { day: 'numeric', month: 'short', year: 'numeric' })
        : d.toLocaleString(undefined, { day: 'numeric', month: 'short', year: 'numeric', hour: 'numeric', minute: '2-digit' });
    });
  }
  window.TM.formatTimes = formatTimes;
  formatTimes();

  /* ---- UI niceties ---- */
  document.addEventListener('click', e => {
    if (e.target.closest('.flash-x')) e.target.closest('.flash').remove();
  });
  document.querySelectorAll('form[data-confirm]').forEach(f =>
    f.addEventListener('submit', e => { if (!confirm(f.dataset.confirm)) e.preventDefault(); }));
  document.querySelectorAll('.drop input[type=file]').forEach(inp =>
    inp.addEventListener('change', () => {
      const t = inp.closest('.drop').querySelector('.drop-t');
      t.textContent = inp.files[0] ? inp.files[0].name : 'Choose a file';
      inp.closest('.drop').classList.toggle('has', !!inp.files[0]);
    }));
  const sb = document.getElementById('sidebar'), scrim = document.getElementById('scrim');
  const toggle = open => { sb?.classList.toggle('open', open); scrim?.classList.toggle('show', open); };
  document.getElementById('menuBtn')?.addEventListener('click', () => toggle(true));
  scrim?.addEventListener('click', () => toggle(false));
  setTimeout(() => document.querySelectorAll('.flash-success').forEach(f => f.remove()), 6000);

  /* ---- background poll: badges + incoming calls ---- */
  const inc = document.getElementById('incoming');
  if (!inc) return;
  let shownCall = null;

  function setBadge(name, n) {
    document.querySelectorAll(`[data-badge="${name}"]`).forEach(b => { b.textContent = n; b.hidden = !n; });
    document.querySelectorAll(`[data-badge-text="${name}"]`).forEach(b => { b.textContent = n; });
  }
  function showIncoming(c) {
    shownCall = c.id;
    document.getElementById('incName').textContent = c.from_name;
    document.getElementById('incAvatar').textContent = c.from_name.replace(/^dr\.?\s+/i, '').split(/\s+/).slice(0, 2).map(w => w[0]).join('').toUpperCase();
    document.getElementById('incType').textContent = c.type === 'video' ? 'Incoming video call' : 'Incoming audio call';
    inc.hidden = false; TM.ring.start();
    document.getElementById('incAccept').onclick = () => { TM.ring.stop(); location.href = `/consult/${c.from_id}?answer=${c.id}`; };
    document.getElementById('incDecline').onclick = async () => {
      TM.ring.stop(); inc.hidden = true; await TM.api(`/api/call/${c.id}/decline`, {});
    };
  }
  async function poll() {
    if (document.hidden && !window.TM_CALL_ACTIVE) return;
    const d = await TM.api('/api/poll');
    if (!d.ok) return;
    setBadge('requests', d.requests); setBadge('messages', d.messages);
    if (d.incoming && !window.TM_CALL_ACTIVE) { if (shownCall !== d.incoming.id) showIncoming(d.incoming); }
    else if (!d.incoming && !inc.hidden) { inc.hidden = true; TM.ring.stop(); shownCall = null; }
    window.dispatchEvent(new CustomEvent('tm:poll', { detail: d }));
  }
  setInterval(poll, 3000); poll();
})();
