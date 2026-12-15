'use strict';
// Editor: effetti che seguono i giocatori (tracciamento AI) e "Analisi gesto" (postura del corpo).
// Usa le variabili dell'editor (model, ph, cur, snap, changed, …): va caricato dopo lo script dell'editor.

// ---------------------------------------------------------------- forme di un effetto che segue i giocatori
function trackZoomAt(t) { const s = model.segs[segIdx(t)] || {}; return {z: s.z || 1, cx: s.cx ?? .5, cy: s.cy ?? .5}; }
function trackShapesAt(o, t) {
  const tr = o.track; if (!tr) return [];
  const i = clamp(Math.round((t - tr.t0) * tr.fps), 0, tr.n - 1);
  const {z, cx, cy} = trackZoomAt(t), Z = p => [(p[0] - cx) * z + .5, (p[1] - cy) * z + .5];
  const c = tr.c || '#ffd60a', w = tr.w || WIDTHS[1];
  if (tr.kind === 'skel') {
    const f = tr.frames[i]; if (!f) return [];
    return [{t: 'skel', k: f.map(q => { const p = Z(q); return [p[0], p[1], q[2]]; }), c, w}];
  }
  const out = [], feet = [], rs = [];
  for (const T of tr.tracks) {
    const q = T[Math.min(i, T.length - 1)]; if (!q) continue;
    const a = Z([q[0], q[1]]), r = q[2] * z;
    feet.push(a); rs.push(r);
    if (tr.style === 'light' || tr.style === 'both') out.push({t: 'light', a, b: [a[0] + r * 1.15, a[1]], c, w});
  }
  if (tr.style !== 'light') {
    if (feet.length > 1 && tr.link) out.push({t: 'chain', pts: feet, rs, c, w});
    else feet.forEach((a, k) => out.push({t: 'spot', fine: true, a, b: [a[0] + rs[k], a[1]], c, w}));
  } else if (feet.length > 1 && tr.link) {
    out.push({t: 'chain', pts: feet, rs: rs.map(() => 0.0001), c, w});
  }
  return out;
}
const trackEnd = o => o.track.t0 + o.track.n / o.track.fps;

// ---------------------------------------------------------------- segui i giocatori
async function followPlayers() {
  if (!cur || !v.videoWidth) { toast('Apri un video'); return; }
  if (playing) stopPlay();
  if (inDeleted(ph)) { toast('Questo tratto è eliminato'); return; }
  if (pitch.busy) return;
  pitch.busy = true;
  try {
    const pts = [];
    for (;;) {
      const r = await pitch.pick(pts.length ? `Segui giocatori — ${pts.length} scelti. Clicca un altro giocatore da collegare, oppure premi "Fatto".`
        : 'Segui giocatore — clicca il giocatore da seguire (sui piedi o sul corpo). Puoi sceglierne più di uno: verranno collegati da una linea.', null, pts.length > 0, 'Fatto');
      if (r === null) return;
      if (r === 'skip') break;
      pts.push(r);
      sk.ghost = pts.map(p => { const q = pitch.Z(p); return {t: 'spot', fine: true, c: '#ff3bd4', w: 0.002, a: q, b: [q[0] + 0.01, q[1]]}; }); sk.render();
      if (pts.length >= 8) break;
    }
    sk.ghost = null; sk.render();
    if (!pts.length) return;
    const ca = clipAt(ph), left = Math.max(0.3, Math.min(ca.c.off + ca.c.dur, (curSeg() || {}).e ?? dur()) - ph);
    const ds = [2, 3, 5, 8].filter(d => d <= left + 0.05);
    const dsel = await pitch.ask('Per quanto tempo lo seguo?', (ds.length ? ds : [Math.round(left * 10) / 10]).map(d => [String(d), String(d).replace('.', ',') + ' s']).concat([['x', 'Annulla']]));
    if (dsel === null || dsel === 'x') return;
    const style = await pitch.ask('Che effetto metto sul giocatore?', [['ring', 'Cerchio sotto i piedi'], ['light', 'Riflettore'], ['both', 'Cerchio + riflettore'], ['x', 'Annulla']]);
    if (style === null || style === 'x') return;
    const d = Math.min(+dsel, left);
    pitch.status(`AI: seguo ${pts.length > 1 ? pts.length + ' giocatori' : 'il giocatore'} fotogramma per fotogramma…`);
    const t0 = ph;
    const r = await api('/api/track', {path: ca.c.path, t: ca.local, dur: d, points: pts});
    pitch.status('');
    const o = {id: uid(), a: t0, b: Math.min(dur(), t0 + r.n / r.fps), shapes: [],
      track: {kind: 'players', t0, fps: r.fps, n: r.n, tracks: r.tracks, style, link: pts.length > 1, c: sk.color, w: WIDTHS[sk.wi]}};
    snap(); model.overlays.push(o); selOv = o.id; changed();
    const lostN = (r.lost || []).reduce((a, b) => a + b, 0);
    toast(lostN > r.n * 0.15 ? 'Fatto, ma in qualche momento l\'ho perso di vista: se sbaglia fermati lì e usa "Correggi da qui"' : 'Fatto: premi play per vederlo. Se in un punto sbaglia, fermati lì e premi "Correggi da qui"', 5000);
  } catch (e) { toast('AI: ' + e.message, 5000); }
  finally { pitch.busy = false; pitch.status(''); sk.ghost = null; sk.render(); }
}

async function correctTrack(o) {
  const tr = o.track; if (!tr || tr.kind !== 'players') return;
  if (playing) stopPlay();
  const i = clamp(Math.round((ph - tr.t0) * tr.fps), 0, tr.n - 1);
  if (i >= tr.n - 1) { toast('Sei alla fine dell\'effetto: torna indietro al punto in cui sbaglia'); return; }
  if (pitch.busy) return;
  pitch.busy = true;
  try {
    let which = 0;
    if (tr.tracks.length > 1) {
      const r = await pitch.pick('Correggi — clicca il cerchio SBAGLIATO (quello da spostare)');
      if (r === null) return;
      let bd = 1e9;
      tr.tracks.forEach((T, k) => { const q = T[i]; const dd = Math.hypot(q[0] - r[0], q[1] - r[1]); if (dd < bd) { bd = dd; which = k; } });
    }
    const p = await pitch.pick('Correggi — ora clicca il giocatore GIUSTO: da qui in avanti seguo lui');
    if (p === null) return;
    pitch.status('AI: ricalcolo da questo punto…');
    const t = tr.t0 + i / tr.fps, ca = clipAt(t), d = Math.min(trackEnd(o), ca.c.off + ca.c.dur) - t;
    const r = await api('/api/track', {path: ca.c.path, t: ca.local, dur: d, points: [p]});
    snap();
    const T = tr.tracks[which], nw = r.tracks[0];
    for (let k = 0; k < nw.length && i + k < T.length; k++) T[i + k] = nw[k];
    changed(); toast('Corretto', 2000);
  } catch (e) { toast('AI: ' + e.message, 5000); }
  finally { pitch.busy = false; pitch.status(''); }
}

// effetti animati → sequenza di immagini per l'esportazione
async function renderTrackSeq(o, onProg) {
  const tr = o.track, H = Math.min(cur.height, 1080), W = Math.round(H * cur.width / cur.height);
  let seq = null;
  for (const s of o.shapes) if (s.t === 'img' || s.t === 'clone') await sk.loadImg(s.id);
  const c = document.createElement('canvas'); c.width = W; c.height = H; const g = c.getContext('2d');
  for (let i = 0; i < tr.n; i++) {
    g.clearRect(0, 0, W, H);
    paintLayers(g, [trackShapesAt(o, tr.t0 + (i + 0.01) / tr.fps), o.shapes], W, H, sk, null, null);
    const r = await api('/api/seq/upload', {seq, i, data: c.toDataURL('image/png')});
    seq = r.seq; onProg && onProg((i + 1) / tr.n);
  }
  return {seq, fps: tr.fps, n: tr.n, t0: tr.t0};
}

// ---------------------------------------------------------------- ANALISI GESTO
// Halpe 26: 0 naso, 5/6 spalle, 7/8 gomiti, 9/10 polsi, 11/12 anche, 13/14 ginocchia, 15/16 caviglie,
//           17 testa, 18 collo, 19 bacino, 20/21 alluci, 22/23 mignoli, 24/25 talloni (sinistra/destra)
const G = {kind: null, tc: null, res: null};
function gsetting(k, d) { return (settings && settings[k]) || d; }

async function gestureStart() {
  if (!cur || !v.videoWidth) { toast('Apri un video'); return; }
  if (playing) stopPlay();
  const m = $('gest'); m.classList.add('show');
  $('gStep1').style.display = ''; $('gRes').style.display = 'none'; $('gFoot').style.display = 'none';
  $('gH').value = gsetting('gkHeight', 188); $('gM').value = gsetting('gkMass', 82);
}
function gestureChoose(kind) {
  G.kind = kind;
  const h = clamp(+$('gH').value || 185, 140, 215), mkg = clamp(+$('gM').value || 80, 40, 140);
  settings = {...settings, gkHeight: h, gkMass: mkg}; api('/api/settings', {gkHeight: h, gkMass: mkg}).catch(() => {});
  $('gest').classList.remove('show');
  const what = kind === 'push' ? 'in cui <b>parte il tiro</b> (il piede dell\'attaccante tocca la palla)' : 'in cui il piede <b>tocca la palla</b>';
  pitch.speedBar(`<b>Analisi gesto</b> — vai al fotogramma ${what} (frecce ← → per spostarti di un fotogramma), poi premi <b>Segna</b>.`,
    [['Segna questo fotogramma', () => gestureMark(), true], ['Annulla', () => pitch.speedBar(null)]]);
}
async function gestureMark() {
  if (!cur) return;
  if (playing) stopPlay();
  pitch.speedBar(null);
  const tc = ph, kind = G.kind;
  const p = await pitch.pick(kind === 'push' ? 'Analisi gesto — clicca il PORTIERE' : 'Analisi gesto — clicca il giocatore che CALCIA');
  if (p === null) return;
  const ca = clipAt(tc), c0 = ca.c.off, c1 = ca.c.off + ca.c.dur;
  const t0 = Math.max(c0, tc - (kind === 'push' ? 0.3 : 0.6)), t1 = Math.min(c1, tc + (kind === 'push' ? 1.3 : 0.6));
  pitch.busy = true;
  pitch.status('AI: analizzo la postura fotogramma per fotogramma… (può richiedere fino a un minuto)');
  try {
    const r = await api('/api/gesture', {path: ca.c.path, t0: t0 - c0, t1: t1 - c0, tc: tc - c0, point: p, ball: true});
    r.t0 += c0;       // tempi del progetto
    G.res = r; G.tc = tc;
    showGesture();
  } catch (e) { toast('Analisi gesto: ' + e.message, 6000); }
  finally { pitch.busy = false; pitch.status(''); }
}

// --- calcoli
const gv = {
  pt(f, i, w, h) { const q = f.k[i]; return q && q[2] > 0.3 ? [q[0] * w, q[1] * h] : null; },
  mid(a, b) { return a && b ? [(a[0] + b[0]) / 2, (a[1] + b[1]) / 2] : (a || b); },
  d(a, b) { return a && b ? Math.hypot(a[0] - b[0], a[1] - b[1]) : null; },
  ang(a, b, c) { // angolo in b (gradi)
    if (!a || !b || !c) return null;
    const u = [a[0] - b[0], a[1] - b[1]], v2 = [c[0] - b[0], c[1] - b[1]];
    const cs = (u[0] * v2[0] + u[1] * v2[1]) / (Math.hypot(...u) * Math.hypot(...v2) || 1);
    return Math.acos(clamp(cs, -1, 1)) * 180 / Math.PI;
  },
  smooth(arr, k = 1) {   // media mobile che salta i buchi
    return arr.map((p, i) => {
      let sx = 0, sy = 0, n = 0;
      for (let j = Math.max(0, i - k); j <= Math.min(arr.length - 1, i + k); j++) if (arr[j]) { sx += arr[j][0]; sy += arr[j][1]; n++; }
      return n ? [sx / n, sy / n] : null;
    });
  },
  pct(a, q) { const s = a.filter(x => x != null && isFinite(x)).sort((x, y) => x - y); return s.length ? s[Math.min(s.length - 1, Math.floor(q * s.length))] : null; },
};
function gestureCompute(r, kind, Hm, mass) {
  const w = r.w, h = r.h, F = r.frames, n = F.length, fps = r.fps, ic = clamp(Math.round((G.tc - r.t0) * fps), 0, n - 1);
  const P = i => j => gv.pt(F[i], j, w, h);
  // scala: somma dei segmenti gamba + busto + testa = ~96% dell'altezza
  const seg = F.map((f, i) => {
    const p = P(i), side = s => { const hip = p(11 + s), kn = p(13 + s), an = p(15 + s); return gv.d(hip, kn) != null && gv.d(kn, an) != null ? gv.d(hip, kn) + gv.d(kn, an) : null; };
    const legs = [side(0), side(1)].filter(x => x != null); if (!legs.length) return null;
    const trunk = gv.d(p(19), p(18)), head = gv.d(p(18), p(17)); if (trunk == null || head == null) return null;
    return Math.max(...legs) + trunk + head;
  });
  const segPx = gv.pct(seg, 0.85);
  if (!segPx) throw new Error('Non riesco a vedere bene il corpo del giocatore: serve una ripresa in cui si vede tutto (piedi compresi)');
  const pxm = segPx / (0.961 * Hm);              // pixel per metro
  const ts = i => (i - ic) / fps;                 // secondi dal contatto
  const pelvis = gv.smooth(F.map((f, i) => P(i)(19) || gv.mid(P(i)(11), P(i)(12))), 1);
  const speed = (arr) => arr.map((p, i) => {
    const a = arr[Math.max(0, i - 1)], b = arr[Math.min(n - 1, i + 1)];
    if (!a || !b || i === 0 || i === n - 1) return null;
    return [(b[0] - a[0]) / 2 * fps / pxm, -(b[1] - a[1]) / 2 * fps / pxm];   // m/s (y verso l'alto)
  });
  const out = {kind, fps, n, ic, pxm, ts, rows: [], chart: null, frames: F, w, h};
  const fmtN = (x, d = 1) => x == null || !isFinite(x) ? '—' : (Math.round(x * 10 ** d) / 10 ** d).toFixed(d).replace('.', ',');
  if (kind === 'push') {
    const vel = speed(pelvis), sp = vel.map(v2 => v2 ? Math.hypot(v2[0], v2[1]) : null);
    const base = pelvis.slice(Math.max(0, ic - 3), ic + 1).filter(Boolean);
    const b0 = base.length ? [base.reduce((a, p) => a + p[0], 0) / base.length, base.reduce((a, p) => a + p[1], 0) / base.length] : pelvis[ic];
    const thr = 0.04 * pxm;   // 4 cm
    let onset = null;
    for (let i = ic; i < n - 2; i++) {
      const ok = k => pelvis[k] && b0 && gv.d(pelvis[k], b0) > thr;
      if (ok(i) && ok(i + 1) && ok(i + 2)) { onset = i; break; }
    }
    // picco di velocità del bacino dopo l'inizio del movimento
    let pk = null;
    for (let i = onset ?? ic; i < n; i++) if (sp[i] != null && (pk == null || sp[i] > sp[pk])) pk = i;
    // stacco: entrambi i piedi sollevati di almeno 4 cm rispetto alla posizione di partenza
    const foot = s => F.map((f, i) => P(i)(24 + s) || P(i)(15 + s));
    let stacco = null;
    if (onset != null) {
      const ys = [0, 1].map(s => { const fs = foot(s); const b = fs.slice(Math.max(0, ic - 3), ic + 1).filter(Boolean); return {fs, y0: b.length ? b.reduce((a, p) => a + p[1], 0) / b.length : null}; });
      const off = (s, i) => ys[s].y0 != null && ys[s].fs[i] && (ys[s].y0 - ys[s].fs[i][1]) > 0.04 * pxm;
      for (let i = onset; i < n; i++) if (off(0, i) && off(1, i)) { stacco = i; break; }
    }
    const knee = s => F.map((f, i) => gv.ang(P(i)(11 + s), P(i)(13 + s), P(i)(15 + s)));
    const rangeIdx = [Math.max(0, (onset ?? ic) - Math.round(0.3 * fps)), stacco ?? pk ?? n - 1];
    const kmin = s => { const k = knee(s).slice(rangeIdx[0], rangeIdx[1] + 1).filter(x => x != null); return k.length ? Math.min(...k) : null; };
    const dir = pk != null && vel[pk] ? (vel[pk][0] > 0 ? 'verso destra' : 'verso sinistra') : '—';
    const trunkAt = i => { const a = P(i)(18), b = P(i)(19); return a && b ? Math.atan2(Math.abs(a[0] - b[0]), b[1] - a[1]) * 180 / Math.PI : null; };
    out.rows.push(['Tempo di reazione', onset != null ? fmtN(ts(onset) * 1000, 0) + ' ms' : 'non rilevato', `dal tiro al primo movimento del bacino (precisione ±${fmtN(1000 / fps, 0)} ms)`]);
    if (stacco != null && onset != null) out.rows.push(['Durata della spinta', fmtN((stacco - onset) / fps * 1000, 0) + ' ms', 'dal primo movimento allo stacco di entrambi i piedi']);
    out.rows.push(['Velocità massima del bacino', pk != null ? fmtN(sp[pk], 2) + ' m/s (' + fmtN(sp[pk] * 3.6, 1) + ' km/h)' : '—', pk != null ? `dopo ${fmtN(ts(pk) * 1000, 0)} ms dal tiro, ${dir} nell'immagine` : '']);
    if (pk != null && vel[pk]) out.rows.push(['Componenti al picco', `laterale ${fmtN(Math.abs(vel[pk][0]), 2)} m/s · verticale ${fmtN(vel[pk][1], 2)} m/s`, 'sul piano dell\'immagine']);
    out.rows.push(['Ginocchio più piegato', `sinistro ${fmtN(kmin(0), 0)}° · destro ${fmtN(kmin(1), 0)}°`, 'angolo minimo prima dello stacco (180° = gamba tesa)']);
    const ti = stacco ?? pk; if (ti != null) out.rows.push(['Inclinazione del busto', fmtN(trunkAt(ti), 0) + '°', stacco != null ? 'allo stacco (0° = busto verticale)' : 'al picco di velocità']);
    if (onset != null && (stacco ?? pk) != null) {
      const e = stacco ?? pk, va = vel[Math.max(onset, 1)] || [0, 0], vb = vel[e] || [0, 0], dt = Math.max(1, e - onset) / fps;
      const ax = (vb[0] - va[0]) / dt, ay = (vb[1] - va[1]) / dt, Fn = mass * Math.hypot(ax, ay + 9.81);
      out.rows.push(['Forza media di spinta (stima)', fmtN(Fn, 0) + ' N · ' + fmtN(Fn / (mass * 9.81), 2) + ' volte il peso', `indicativa: dall'accelerazione del bacino (peso ${mass} kg)`]);
      const vv = Math.hypot(vb[0], vb[1]);
      out.rows.push(['Potenza media (stima)', fmtN(0.5 * mass * vv * vv / dt, 0) + ' W', 'indicativa: energia del bacino allo stacco / durata della spinta']);
    }
    out.chart = {label: 'Velocità del bacino (m/s)', y: sp, marks: [[ic, 'tiro', '#ff3b30'], [onset, 'reazione', '#ffd60a'], [stacco, 'stacco', '#34c759'], [pk, 'picco', '#32ade6']]};
    out.summary = ['ANALISI SPINTA', onset != null ? 'Reazione ' + fmtN(ts(onset) * 1000, 0) + ' ms' : null, pk != null ? 'Velocità max ' + fmtN(sp[pk], 2) + ' m/s' : null,
      stacco != null && onset != null ? 'Spinta ' + fmtN((stacco - onset) / fps * 1000, 0) + ' ms' : null].filter(Boolean).join('\n');
  } else {
    // calcio: gamba che calcia = caviglia più veloce prima del contatto
    const ank = s => gv.smooth(F.map((f, i) => P(i)(20 + s) || P(i)(15 + s)), 0);
    const va = [0, 1].map(s => speed(ank(s)).map(v2 => v2 ? Math.hypot(v2[0], v2[1]) : null));
    const win = [Math.max(0, ic - Math.round(0.15 * fps)), ic];
    const peak = s => Math.max(0, ...va[s].slice(win[0], win[1] + 1).filter(x => x != null));
    const kick = peak(0) >= peak(1) ? 0 : 1, sup = 1 - kick;
    const side = ['sinistro', 'destro'];
    // palla dopo il contatto: retta sui primi punti trovati
    const bp = [];
    for (let i = ic + 1; i < Math.min(n, ic + 1 + Math.round(0.25 * fps)); i++) { const b = F[i].ball; if (b) bp.push([i, b[0] * w, b[1] * h]); }
    let ballV = null, ballA = null;
    if (bp.length >= 2) {
      const m = bp.length, mt = bp.reduce((a, q) => a + q[0], 0) / m, mx = bp.reduce((a, q) => a + q[1], 0) / m, my = bp.reduce((a, q) => a + q[2], 0) / m;
      let sxx = 0, sx = 0, sy = 0; bp.forEach(q => { sxx += (q[0] - mt) ** 2; sx += (q[0] - mt) * (q[1] - mx); sy += (q[0] - mt) * (q[2] - my); });
      const vx = sx / (sxx || 1) * fps / pxm, vy = -sy / (sxx || 1) * fps / pxm;
      ballV = Math.hypot(vx, vy); ballA = Math.atan2(vy, Math.abs(vx)) * 180 / Math.PI;
    }
    const ballAt = (() => { for (let d = 0; d <= 3; d++) for (const i of [ic - d, ic + d]) if (F[i] && F[i].ball) return [F[i].ball[0] * w, F[i].ball[1] * h]; return null; })();
    const supF = P(ic)(15 + sup), kickK = gv.ang(P(ic)(11 + kick), P(ic)(13 + kick), P(ic)(15 + kick));
    const neck = P(ic)(18), hip = P(ic)(19);
    let lean = null, leanDir = '';
    if (neck && hip) {
      const dx = neck[0] - hip[0], dirB = bp.length >= 2 ? Math.sign(bp[bp.length - 1][1] - bp[0][1]) : 0;
      lean = Math.atan2(Math.abs(dx), hip[1] - neck[1]) * 180 / Math.PI;
      leanDir = dirB ? (Math.sign(dx) === dirB ? 'in avanti' : 'all\'indietro') : '';
    }
    out.rows.push(['Gamba che calcia', side[kick], 'piede d\'appoggio: ' + side[sup]]);
    out.rows.push(['Velocità del piede prima del contatto', fmtN(peak(kick) * 3.6, 0) + ' km/h', 'massima negli ultimi 0,15 s']);
    out.rows.push(['Velocità iniziale della palla', ballV != null ? fmtN(ballV * 3.6, 0) + ' km/h (' + fmtN(ballV, 1) + ' m/s)' : 'palla non riconosciuta dopo il contatto', 'stima sul piano dell\'immagine (ripresa di lato = più precisa)']);
    out.rows.push(['Angolo di uscita della palla', ballA != null ? fmtN(ballA, 0) + '°' : '—', '0° = rasoterra; serve una ripresa di lato']);
    out.rows.push(['Piede d\'appoggio → palla', supF && ballAt ? fmtN(Math.abs(supF[0] - ballAt[0]) / pxm * 100, 0) + ' cm' : '—', 'distanza orizzontale al contatto']);
    out.rows.push(['Ginocchio della gamba che calcia', fmtN(kickK, 0) + '°', 'al contatto (180° = gamba tesa)']);
    out.rows.push(['Busto', lean != null ? fmtN(lean, 0) + '° ' + leanDir : '—', 'inclinazione al contatto (0° = verticale)']);
    out.chart = {label: `Velocità del piede ${side[kick]} (km/h)`, y: va[kick].map(x => x == null ? null : x * 3.6), marks: [[ic, 'contatto', '#ff3b30']]};
    out.summary = ['ANALISI CALCIO', ballV != null ? 'Palla ' + fmtN(ballV * 3.6, 0) + ' km/h' : null, ballA != null ? 'Uscita ' + fmtN(ballA, 0) + '°' : null, 'Piede ' + fmtN(peak(kick) * 3.6, 0) + ' km/h'].filter(Boolean).join('\n');
  }
  out.scale = `Scala: ${fmtN(pxm / 100 * (r.src_w / w), 2)} pixel per cm (dall'altezza di ${Math.round(Hm * 100)} cm)`;
  return out;
}

function showGesture() {
  const r = G.res, Hm = clamp(+(settings.gkHeight || 188), 140, 215) / 100, mass = clamp(+(settings.gkMass || 82), 40, 140);
  let res;
  try { res = gestureCompute(r, G.kind, Hm, mass); } catch (e) { toast(e.message, 6000); return; }
  G.out = res;
  $('gStep1').style.display = 'none'; $('gRes').style.display = ''; $('gFoot').style.display = '';
  $('gTitle').textContent = G.kind === 'push' ? 'Analisi gesto — spinta del portiere' : 'Analisi gesto — calcio';
  const tb = $('gTable'); tb.innerHTML = '';
  res.rows.forEach(([a, b, c]) => { const tr = document.createElement('div'); tr.className = 'grow'; tr.innerHTML = `<div class="gk">${a}</div><div class="gv">${b}</div><div class="gn">${c || ''}</div>`; tb.append(tr); });
  const okN = r.frames.filter(f => f.ok).length;
  $('gNote').textContent = `${r.n} fotogrammi a ${Math.round(r.fps)} al secondo · giocatore seguito in ${Math.round(okN / r.n * 100)}% dei fotogrammi · ${res.scale}. Le misure sono sul piano dell'immagine: più la ripresa è di lato e ravvicinata, più sono precise.`;
  drawGestureChart(res);
  $('gest').classList.add('show');
}
function drawGestureChart(res) {
  const c = $('gChart'), dpr = window.devicePixelRatio || 1, W = c.clientWidth || 560, H = 150;
  c.width = W * dpr; c.height = H * dpr; const g = c.getContext('2d'); g.scale(dpr, dpr); g.clearRect(0, 0, W, H);
  const y = res.chart.y, n = y.length, vals = y.filter(x => x != null), mx = Math.max(0.1, ...vals) * 1.1;
  const L = 34, R = 10, T = 18, B = 22, X = i => L + (W - L - R) * i / Math.max(1, n - 1), Y = val => T + (H - T - B) * (1 - val / mx);
  g.font = '11px "Segoe UI",system-ui,sans-serif'; g.fillStyle = '#9aa0a6'; g.fillText(res.chart.label, L, 12);
  g.strokeStyle = 'rgba(255,255,255,.1)'; g.lineWidth = 1;
  for (let k = 0; k <= 4; k++) { const vv = mx * k / 4, yy = Y(vv); g.beginPath(); g.moveTo(L, yy); g.lineTo(W - R, yy); g.stroke(); g.fillText((Math.round(vv * 10) / 10).toString().replace('.', ','), 4, yy + 4); }
  for (const [i, lbl, col] of res.chart.marks) {
    if (i == null) continue;
    g.strokeStyle = col; g.setLineDash([4, 3]); g.beginPath(); g.moveTo(X(i), T); g.lineTo(X(i), H - B); g.stroke(); g.setLineDash([]);
    g.fillStyle = col; g.fillText(lbl, Math.min(W - R - 50, X(i) + 3), H - 8);
  }
  g.strokeStyle = '#ffb547'; g.lineWidth = 2; g.beginPath(); let st = false;
  y.forEach((val, i) => { if (val == null) { st = false; return; } if (!st) { g.moveTo(X(i), Y(val)); st = true; } else g.lineTo(X(i), Y(val)); });
  g.stroke();
}
function gestureSkeleton() {
  const r = G.res; if (!r) return;
  const o = {id: uid(), a: r.t0, b: Math.min(dur(), r.t0 + r.n / r.fps), shapes: [],
    track: {kind: 'skel', t0: r.t0, fps: r.fps, n: r.n, frames: r.frames.map(f => f.k), c: '#ffffff', w: WIDTHS[0]}};
  snap(); model.overlays.push(o); selOv = o.id; changed();
  $('gest').classList.remove('show'); toast('Scheletro aggiunto sul video: premi play per vederlo (si esporta anche nel video)', 4000);
}
function gestureText() {
  if (!G.out) return;
  const tc = G.tc, o = {id: uid(), a: tc, b: Math.min(dur(), tc + 3), shapes: [{t: 'text', p: [0.03, 0.06], s: G.out.summary, c: '#ffffff', size: TEXT_SIZES[1], bg: true}]};
  snap(); model.overlays.push(o); selOv = o.id; changed();
  $('gest').classList.remove('show'); toast('Dati aggiunti sul video per 3 s (trascina i bordi della barra azzurra per cambiarne la durata)', 4000);
}
