'use strict';
// Funzioni condivise tra Visualizzatore ed Editor.
const Q = new URLSearchParams(location.search);
const T = Q.get('t') || '';
const $ = id => document.getElementById(id);

const WID = Math.random().toString(36).slice(2, 10);
const OFFLINE_MSG = 'Il programma Taglio in background non risponde (forse si è chiuso). Chiudi questa finestra e riapri Taglio: il lavoro è salvato.';
async function api(path, body) {
  let r;
  try { r = await fetch(path + '?t=' + encodeURIComponent(T) + '&w=' + WID, {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(body || {})}); }
  catch (e) { throw new Error(OFFLINE_MSG); }
  const j = await r.json().catch(() => ({error: 'Risposta non valida'}));
  if (j.error) throw new Error(j.error);
  return j;
}
async function apiGet(path) {
  let r;
  try { r = await fetch(path + (path.includes('?') ? '&' : '?') + 't=' + encodeURIComponent(T) + '&w=' + WID); }
  catch (e) { throw new Error(OFFLINE_MSG); }
  return r.json();
}
const mediaUrl = p => '/media?t=' + encodeURIComponent(T) + '&p=' + encodeURIComponent(p);
const assetUrl = id => '/asset?t=' + encodeURIComponent(T) + '&id=' + encodeURIComponent(id);
const thumbsUrl = p => '/thumbs?t=' + encodeURIComponent(T) + '&p=' + encodeURIComponent(p) + '&r=' + Date.now();

const clamp = (x, a, b) => Math.max(a, Math.min(b, x));
function fmt(t, frac = true) {
  if (!isFinite(t)) t = 0;
  const neg = t < 0; t = Math.abs(t);
  const h = Math.floor(t / 3600), m = Math.floor(t / 60) % 60, s = Math.floor(t % 60), cs = Math.floor((t % 1) * 100);
  const p = n => String(n).padStart(2, '0');
  return (neg ? '-' : '') + (h ? h + ':' + p(m) : p(m)) + ':' + p(s) + (frac ? '.' + p(cs) : '');
}
function fmtSize(b) {
  if (b >= 1e9) return (b / 1e9).toFixed(2).replace('.', ',') + ' GB';
  if (b >= 1e6) return Math.round(b / 1e6) + ' MB';
  return Math.max(1, Math.round(b / 1e3)) + ' KB';
}
const fmtSec = s => (Math.round(s * 10) / 10).toFixed(1).replace('.', ',') + ' s';
const baseName = p => p.split(/[\\/]/).pop();
const dirName = p => p.replace(/[\\/][^\\/]*$/, '');

let _toastT;
function toast(msg, ms = 2600) {
  let el = $('toast');
  if (!el) { el = document.createElement('div'); el.id = 'toast'; document.body.appendChild(el); }
  el.innerHTML = msg; el.classList.add('show');
  clearTimeout(_toastT); _toastT = setTimeout(() => el.classList.remove('show'), ms);
}
const isTyping = () => {
  const a = document.activeElement; if (!a) return false;
  if (a.isContentEditable) return true;
  return ['INPUT', 'SELECT', 'TEXTAREA'].includes(a.tagName) && !['checkbox', 'range', 'button'].includes(a.type);
};

// Rotella / trackpad. Restituisce lo spostamento e se arriva da una rotella del mouse a scatti.
function wheelInfo(e, invert) {
  const mult = e.deltaMode === 1 ? 16 : e.deltaMode === 2 ? 400 : 1;
  const dx = e.deltaX * mult, dy = e.deltaY * mult;
  const horiz = Math.abs(dx) > Math.abs(dy);
  const notch = !horiz && e.deltaX === 0 && (e.deltaMode !== 0 || (e.wheelDeltaY && Math.abs(e.wheelDeltaY) % 120 === 0 && Math.abs(dy) >= 50));
  let d = horiz ? dx : dy;
  if (invert) d = -d;
  return {d, notch, horiz};
}

// Ricerca nel video senza accodare decine di richieste: tiene solo l'ultima.
class Seeker {
  constructor(video) {
    this.v = video; this.pending = null;
    video.addEventListener('seeked', () => this._go());
  }
  seek(t) { this.pending = t; if (!this.v.seeking) this._go(); }
  _go() {
    if (this.pending == null || !this.v.src) return;
    const t = this.pending; this.pending = null;
    try { this.v.currentTime = t; } catch (e) {}
  }
  get busy() { return this.v.seeking || this.pending != null; }
}

// Prepara un file per la riproduzione: diretto, cambio contenitore o conversione (Quick Sync).
async function playableSrc(path, force, onStatus) {
  const r = await api('/api/prepare', {path, force});
  if (r.ready) return r;
  onStatus && onStatus(r.mode, 0, '');
  return new Promise((res, rej) => {
    const poll = async () => {
      let j;
      try { j = await apiGet('/api/job?id=' + r.job); } catch (e) { setTimeout(poll, 800); return; }
      if (j.status === 'completato') { onStatus && onStatus(null); res({...r, ready: true}); }
      else if (j.status === 'errore' || j.status === 'annullato') rej(new Error(j.error || 'Conversione non riuscita'));
      else { onStatus && onStatus(r.mode, j.progress || 0, j.speed || ''); setTimeout(poll, 400); }
    };
    poll();
  });
}
function attachSrc(video, src, timeout = 9000) {
  return new Promise((res, rej) => {
    let done = false;
    const ok = () => { if (done) return; if (!video.videoWidth) { fail(); return; } done = true; clean(); res(); };
    const fail = () => { if (done) return; done = true; clean(); rej(new Error('non riproducibile')); };
    const clean = () => { video.removeEventListener('loadeddata', ok); video.removeEventListener('error', fail); clearTimeout(tm); };
    video.addEventListener('loadeddata', ok); video.addEventListener('error', fail);
    const tm = setTimeout(fail, timeout);
    video.src = mediaUrl(src); video.load();
  });
}
async function loadVideo(video, info, onStatus) {
  let r = await playableSrc(info.path, null, onStatus);
  try { await attachSrc(video, r.src); return r; }
  catch (e) {
    if (r.mode === 'transcode') throw e;
    onStatus && onStatus('transcode', 0, '');
    r = await playableSrc(info.path, 'transcode', onStatus);
    await attachSrc(video, r.src, 20000);
    return r;
  }
}
const prepLabel = m => m === 'remux' ? 'Preparo il file (pochi secondi)…' : 'Converto il formato con la GPU per poterlo vedere…';

// Ping: tiene in vita il programma finché la finestra è aperta.
function keepAlive() {
  let fails = 0;
  setInterval(() => apiGet('/api/ping').then(() => { fails = 0; }).catch(() => { if (++fails === 2) toast(OFFLINE_MSG, 12000); }), 20000);
  apiGet('/api/ping').catch(() => {});
  document.addEventListener('visibilitychange', () => { if (!document.hidden) apiGet('/api/ping').catch(() => {}); });
  window.addEventListener('pagehide', () => navigator.sendBeacon('/api/bye?t=' + encodeURIComponent(T) + '&w=' + WID));
}

// Niente zoom della pagina con Ctrl+rotella / pizzico / Ctrl +-
window.addEventListener('wheel', e => { if (e.ctrlKey) e.preventDefault(); }, {passive: false});
window.addEventListener('keydown', e => { if ((e.ctrlKey || e.metaKey) && ['+', '-', '=', '0'].includes(e.key)) e.preventDefault(); });
document.addEventListener('dragover', e => e.preventDefault());
document.addEventListener('drop', e => e.preventDefault());
