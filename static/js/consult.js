/* TeleMed – consultations: contact list, persistent chat, WebRTC audio/video calls */
(() => {
  const boot = JSON.parse(document.getElementById('boot').textContent);
  const $ = s => document.querySelector(s);
  const peer = boot.peer;
  const esc = s => s.replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
  const initials = n => n.replace(/^dr\.?\s+/i, '').split(/\s+/).slice(0, 2).map(w => w[0]).join('').toUpperCase();
  const fmtTime = iso => new Date(iso).toLocaleTimeString(undefined, { hour: 'numeric', minute: '2-digit' });
  const fmtDay = iso => {
    const d = new Date(iso), t = new Date(), y = new Date(Date.now() - 864e5);
    if (d.toDateString() === t.toDateString()) return 'Today';
    if (d.toDateString() === y.toDateString()) return 'Yesterday';
    return d.toLocaleDateString(undefined, { weekday: 'short', day: 'numeric', month: 'short', year: 'numeric' });
  };
  const fmtDur = s => `${Math.floor(s / 60)}:${String(s % 60).padStart(2, '0')}`;
  const ICON = {
    video: '<svg viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="m22 8-6 4 6 4V8z"/><rect x="2" y="6" width="14" height="12" rx="2"/></svg>',
    phone: '<svg viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M22 16.92v3a2 2 0 0 1-2.18 2 19.79 19.79 0 0 1-8.63-3.07 19.5 19.5 0 0 1-6-6 19.79 19.79 0 0 1-3.07-8.67A2 2 0 0 1 4.11 2h3a2 2 0 0 1 2 1.72c.13.96.36 1.9.7 2.81a2 2 0 0 1-.45 2.11L8.09 9.91a16 16 0 0 0 6 6l1.27-1.27a2 2 0 0 1 2.11-.45c.91.34 1.85.57 2.81.7A2 2 0 0 1 22 16.92z"/></svg>',
  };

  /* =============== Contacts =============== */
  let contacts = [];
  const listEl = $('#contactList');
  function renderContacts() {
    const term = ($('#contactSearch').value || '').toLowerCase();
    const rows = contacts.filter(c => !term || c.name.toLowerCase().includes(term) || c.sub.toLowerCase().includes(term));
    listEl.innerHTML = rows.length ? rows.map(c => `
      <a class="contact ${peer && peer.id === c.id ? 'active' : ''}" href="/consult/${c.id}">
        <span class="avatar">${esc(initials(c.name))}</span>
        <span class="c-main"><strong>${esc(c.name)}</strong>
          <small>${esc(c.preview || c.sub)}</small></span>
        <span class="c-side">${c.last_at ? `<time>${fmtTime(c.last_at)}</time>` : ''}${c.unread ? `<b class="badge">${c.unread}</b>` : ''}</span>
      </a>`).join('') : '<p class="muted pad">No matches.</p>';
  }
  async function loadContacts() {
    const d = await TM.api('/api/contacts');
    if (d.ok) { contacts = d.contacts; renderContacts(); }
  }
  $('#contactSearch').addEventListener('input', renderContacts);
  loadContacts(); setInterval(loadContacts, 5000);

  if (!peer) return;

  /* =============== Chat =============== */
  const box = $('#messages');
  const seen = new Set();
  let lastId = 0, firstId = 0, lastDay = '', loadingOlder = false;

  function bubble(m) {
    if (m.kind === 'call') {
      const c = m.call, label = c.type === 'video' ? 'Video call' : 'Audio call';
      let text;
      if (c.status === 'ended') text = `${label} · ${fmtDur(c.duration)}`;
      else if (c.status === 'declined') text = `${label} declined`;
      else text = m.mine ? `${label} · no answer` : `Missed ${label.toLowerCase()}`;
      const bad = c.status !== 'ended';
      return `<div class="msg-call ${bad ? 'bad' : ''}" data-id="${m.id}">${ICON[c.type === 'video' ? 'video' : 'phone']}<span>${text}</span><time>${fmtTime(m.created_at)}</time></div>`;
    }
    return `<div class="msg ${m.mine ? 'mine' : 'theirs'}" data-id="${m.id}"><p>${esc(m.body).replace(/\n/g, '<br>')}</p><time>${fmtTime(m.created_at)}</time></div>`;
  }
  const dayDiv = iso => `<div class="day"><span>${fmtDay(iso)}</span></div>`;

  function append(msgs) {
    const nearBottom = box.scrollHeight - box.scrollTop - box.clientHeight < 120;
    let html = '';
    for (const m of msgs) {
      if (seen.has(m.id)) continue;
      seen.add(m.id);
      const day = new Date(m.created_at).toDateString();
      if (day !== lastDay) { html += dayDiv(m.created_at); lastDay = day; }
      html += bubble(m);
      lastId = Math.max(lastId, m.id);
    }
    if (html) { box.insertAdjacentHTML('beforeend', html); if (nearBottom || !firstId) box.scrollTop = box.scrollHeight; }
  }

  async function loadHistory() {
    const d = await TM.api(`/api/messages?peer=${peer.id}`);
    if (!d.ok) return;
    if (!d.messages.length) {
      box.innerHTML = `<div class="chat-hello"><span class="avatar xl">${esc(initials(peer.name))}</span><h3>${esc(peer.name)}</h3><p>No messages yet. Say hello — your conversation will be saved here.</p></div>`;
    } else {
      box.innerHTML = '';
      if (d.has_more) box.insertAdjacentHTML('afterbegin', '<button class="older" id="older">Load earlier messages</button>');
      append(d.messages);
      firstId = d.messages[0].id;
      box.scrollTop = box.scrollHeight;
      $('#older')?.addEventListener('click', loadOlder);
    }
    firstId = firstId || 1;
  }
  async function loadOlder() {
    if (loadingOlder) return; loadingOlder = true;
    const d = await TM.api(`/api/messages?peer=${peer.id}&before=${firstId}`);
    loadingOlder = false;
    if (!d.ok || !d.messages.length) return;
    const prevH = box.scrollHeight;
    let html = '', day = '';
    for (const m of d.messages) {
      if (seen.has(m.id)) continue; seen.add(m.id);
      const dd = new Date(m.created_at).toDateString();
      if (dd !== day) { html += dayDiv(m.created_at); day = dd; }
      html += bubble(m);
    }
    $('#older')?.remove();
    box.insertAdjacentHTML('afterbegin', (d.has_more ? '<button class="older" id="older">Load earlier messages</button>' : '') + html);
    $('#older')?.addEventListener('click', loadOlder);
    firstId = d.messages[0].id;
    box.scrollTop = box.scrollHeight - prevH;
  }
  async function pollMessages() {
    if (!lastId && !box.querySelector('.msg,.msg-call')) {
      // empty conversation: still look for first message
      const d = await TM.api(`/api/messages?peer=${peer.id}&after=0`);
      if (d.ok && d.messages.length) { box.innerHTML = ''; append(d.messages); firstId = d.messages[0].id; }
      return;
    }
    const d = await TM.api(`/api/messages?peer=${peer.id}&after=${lastId}`);
    if (d.ok && d.messages.length) append(d.messages);
  }

  const input = $('#msgInput');
  const autosize = () => { input.style.height = 'auto'; input.style.height = Math.min(input.scrollHeight, 120) + 'px'; };
  input.addEventListener('input', autosize);
  input.addEventListener('keydown', e => { if (e.key === 'Enter' && !e.shiftKey) { e.preventDefault(); $('#composer').requestSubmit(); } });
  $('#composer').addEventListener('submit', async e => {
    e.preventDefault();
    const body = input.value.trim(); if (!body) return;
    input.value = ''; autosize();
    const d = await TM.api('/api/messages', { to: peer.id, body });
    if (!d.ok) { TM.toast(d.error || 'Message not sent', 'error'); input.value = body; return; }
    if (!box.querySelector('.msg,.msg-call')) box.innerHTML = '';
    append([d.message]); loadContacts();
  });

  loadHistory().then(() => { setInterval(pollMessages, 1500); });

  /* =============== Calls (WebRTC) =============== */
  const RTC_CONFIG = { iceServers: [{ urls: 'stun:stun.l.google.com:19302' }, { urls: 'stun:stun1.l.google.com:19302' }] };
  const layer = $('#callLayer'), remoteV = $('#remoteVideo'), localV = $('#localVideo');
  let call = null;

  const setStatus = t => { $('#callStatus').textContent = t; };
  function mediaError(e) {
    if (!navigator.mediaDevices) return 'Calls need a secure page: open the site at http://localhost:5000 or over https.';
    if (e && (e.name === 'NotAllowedError' || e.name === 'SecurityError')) return 'Camera/microphone permission was blocked. Allow access in your browser and try again.';
    if (e && (e.name === 'NotFoundError' || e.name === 'OverconstrainedError')) return 'No camera or microphone was found on this device.';
    return 'Could not start your camera/microphone.';
  }
  async function getMedia(type) {
    if (!navigator.mediaDevices?.getUserMedia) throw { name: 'SecurityError' };
    return navigator.mediaDevices.getUserMedia({ audio: { echoCancellation: true, noiseSuppression: true }, video: type === 'video' ? { width: { ideal: 1280 }, height: { ideal: 720 } } : false });
  }

  function openCallUI(type, stream, status) {
    window.TM_CALL_ACTIVE = true; TM.ring.stop();
    layer.hidden = false;
    layer.classList.toggle('is-audio', type === 'audio');
    localV.srcObject = stream;
    $('#btnCam').hidden = type === 'audio';
    $('#btnMute').classList.remove('off'); $('#btnCam').classList.remove('off');
    setStatus(status);
    $('#btnVideo').disabled = $('#btnAudio').disabled = true;
  }

  function newCall(id, type, caller, stream) {
    return { id, type, caller, stream, pc: null, after: 0, pending: [], haveRemote: false, offered: false,
             timer: null, poller: null, ringTimeout: null, startedAt: 0, over: false };
  }

  async function setupPeer() {
    const pc = new RTCPeerConnection(RTC_CONFIG);
    call.pc = pc;
    call.stream.getTracks().forEach(t => pc.addTrack(t, call.stream));
    pc.ontrack = ev => {
      remoteV.srcObject = ev.streams[0];
      remoteV.play().catch(() => layer.addEventListener('click', () => remoteV.play(), { once: true }));
    };
    pc.onicecandidate = ev => { if (ev.candidate) signal('ice', ev.candidate.toJSON()); };
    pc.onconnectionstatechange = () => {
      if (!call || call.pc !== pc) return;
      const s = pc.connectionState;
      if (s === 'connected') {
        setStatus('Connected');
        if (!call.startedAt) {
          call.startedAt = Date.now();
          call.timer = setInterval(() => setStatus(fmtDur(Math.floor((Date.now() - call.startedAt) / 1000))), 1000);
        }
      } else if (s === 'disconnected') setStatus('Reconnecting…');
      else if (s === 'failed') { TM.toast('The connection was lost.', 'error'); hangup(); }
    };
  }
  const signal = (kind, payload) => call && TM.api(`/api/call/${call.id}/signal`, { kind, payload });

  async function flushIce() {
    for (const c of call.pending.splice(0)) { try { await call.pc.addIceCandidate(c); } catch (e) {} }
  }
  async function handleSignal(s) {
    const c = call; if (!c || c.over) return;
    try {
      if (s.kind === 'offer' && !c.caller && !c.offered) {
        c.offered = true;
        await c.pc.setRemoteDescription(s.payload); c.haveRemote = true; await flushIce();
        const ans = await c.pc.createAnswer(); await c.pc.setLocalDescription(ans);
        signal('answer', c.pc.localDescription);
        setStatus('Connecting…');
      } else if (s.kind === 'answer' && c.caller && !c.haveRemote) {
        await c.pc.setRemoteDescription(s.payload); c.haveRemote = true; await flushIce();
        setStatus('Connecting…');
      } else if (s.kind === 'ice') {
        if (c.haveRemote) await c.pc.addIceCandidate(s.payload); else c.pending.push(s.payload);
      }
    } catch (e) { console.warn('signal error', e); }
  }
  function startPolling() {
    const tick = async () => {
      const c = call; if (!c || c.over) return;
      const d = await TM.api(`/api/call/${c.id}/signals?after=${c.after}`);
      if (call !== c) return;
      if (d.ok) {
        for (const s of d.signals) { c.after = s.id; await handleSignal(s); }
        if (['ended', 'declined', 'cancelled', 'missed'].includes(d.status)) {
          const msg = { declined: `${peer.name} declined the call.`, missed: 'No answer.', cancelled: 'Call cancelled.', ended: 'Call ended.' }[d.status];
          return finish(msg);
        }
        if (d.status === 'active' && c.caller && c.ringTimeout) { clearTimeout(c.ringTimeout); c.ringTimeout = null; if (!c.startedAt) setStatus('Connecting…'); }
      }
      c.poller = setTimeout(tick, 700);
    };
    tick();
  }

  async function startCall(type) {
    if (call) return;
    let stream;
    try { stream = await getMedia(type); } catch (e) { TM.toast(mediaError(e), 'error'); return; }
    const r = await TM.api('/api/call/start', { peer: peer.id, type });
    if (!r.ok) { stream.getTracks().forEach(t => t.stop()); TM.toast(r.error || 'Could not start the call.', 'error'); return; }
    call = newCall(r.call.id, type, true, stream);
    openCallUI(type, stream, 'Calling…');
    call.ringTimeout = setTimeout(() => { if (call && !call.startedAt) { TM.toast('No answer.', 'info'); hangup(); } }, 44000);
    try {
      await setupPeer();
      const offer = await call.pc.createOffer(); await call.pc.setLocalDescription(offer);
      await signal('offer', call.pc.localDescription);
      startPolling();
    } catch (e) { console.error(e); TM.toast('Could not set up the call.', 'error'); hangup(); }
  }

  async function answerCall(id) {
    const info = await TM.api(`/api/call/${id}`);
    if (!info.ok || info.call.status !== 'ringing') { TM.toast('That call has already ended.', 'info'); history.replaceState(null, '', `/consult/${peer.id}`); return; }
    let stream;
    try { stream = await getMedia(info.call.type); }
    catch (e) { TM.toast(mediaError(e), 'error'); await TM.api(`/api/call/${id}/decline`, {}); return; }
    const acc = await TM.api(`/api/call/${id}/accept`, {});
    if (!acc.ok) { stream.getTracks().forEach(t => t.stop()); TM.toast(acc.error || 'Call already ended.', 'info'); return; }
    call = newCall(id, info.call.type, false, stream);
    openCallUI(info.call.type, stream, 'Connecting…');
    history.replaceState(null, '', `/consult/${peer.id}`);
    try { await setupPeer(); startPolling(); }
    catch (e) { console.error(e); TM.toast('Could not set up the call.', 'error'); hangup(); }
  }

  function finish(message) {
    const c = call; if (!c) return;
    c.over = true; call = null;
    clearTimeout(c.poller); clearTimeout(c.ringTimeout); clearInterval(c.timer);
    c.stream.getTracks().forEach(t => t.stop());
    try { c.pc && c.pc.close(); } catch (e) {}
    remoteV.srcObject = null; localV.srcObject = null;
    layer.hidden = true; window.TM_CALL_ACTIVE = false;
    $('#btnVideo').disabled = $('#btnAudio').disabled = false;
    if (message) TM.toast(message, 'info');
    pollMessages(); loadContacts();
  }
  async function hangup() {
    const c = call; if (!c) return;
    const dur = c.startedAt ? Math.floor((Date.now() - c.startedAt) / 1000) : 0;
    finish(c.startedAt ? `Call ended · ${fmtDur(dur)}` : null);
    await TM.api(`/api/call/${c.id}/end`, {});
    pollMessages();
  }

  $('#btnAudio').addEventListener('click', () => startCall('audio'));
  $('#btnVideo').addEventListener('click', () => startCall('video'));
  $('#btnHang').addEventListener('click', hangup);
  $('#btnMute').addEventListener('click', e => {
    if (!call) return;
    const t = call.stream.getAudioTracks()[0]; if (!t) return;
    t.enabled = !t.enabled; e.currentTarget.classList.toggle('off', !t.enabled);
    e.currentTarget.innerHTML = t.enabled ? ICONS.mic : ICONS.micOff;
  });
  $('#btnCam').addEventListener('click', e => {
    if (!call) return;
    const t = call.stream.getVideoTracks()[0]; if (!t) return;
    t.enabled = !t.enabled; e.currentTarget.classList.toggle('off', !t.enabled);
    e.currentTarget.innerHTML = t.enabled ? ICONS.cam : ICONS.camOff;
  });
  const svg = p => `<svg class="ico" width="22" height="22" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round">${p}</svg>`;
  const ICONS = {
    mic: $('#btnMute').innerHTML,
    micOff: svg('<path d="m1 1 22 22"/><path d="M9 9v3a3 3 0 0 0 5.12 2.12M15 9.34V4a3 3 0 0 0-5.94-.6"/><path d="M17 16.95A7 7 0 0 1 5 12v-2m14 0v2a7 7 0 0 1-.11 1.23"/><path d="M12 19v4M8 23h8"/>'),
    cam: $('#btnCam').innerHTML,
    camOff: svg('<path d="M16 16v1a2 2 0 0 1-2 2H3a2 2 0 0 1-2-2V7a2 2 0 0 1 2-2h2m5.66 0H14a2 2 0 0 1 2 2v3.34l1 1L23 7v10"/><path d="m1 1 22 22"/>'),
  };

  // tell the server if the tab is closed mid-call
  window.addEventListener('pagehide', () => {
    if (call) { const fd = new FormData(); fd.append('csrf', TM.csrf()); navigator.sendBeacon(`/api/call/${call.id}/end`, fd); }
  });

  if (boot.answer) answerCall(boot.answer);
})();
