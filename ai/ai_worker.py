# -*- coding: utf-8 -*-
"""
Riconoscimento dei giocatori per Taglio (processo separato).
Usa OpenVINO (Intel) sulla NPU, se presente, altrimenti sulla GPU Arc, altrimenti sulla CPU.
Modello: YOLOv8s-seg (segmentazione persone), ingresso fisso 1280x736.

Protocollo: una riga JSON per richiesta su stdin  {"id": ..., "src": "frame.jpg", "out": "maschera.png"}
            una riga JSON per risposta su stdout {"id": ..., "ok": true, "count": 22, "ms": 85}
"""
import json
import os
import sys
import time

import numpy as np
from PIL import Image

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

HERE = os.environ.get("TAGLIO_AI_DIR") or os.path.dirname(os.path.abspath(__file__))
MODEL = os.path.join(HERE, "yolov8s-seg.onnx")
FB_MODEL = os.path.join(HERE, "calcio", "football-player-detection-v9.xml")
POSE_MODEL = os.path.join(HERE, "pose", "rtmpose-x-halpe26.xml")   # postura: 26 punti (piedi compresi)
PW, PH = 288, 384
IW, IH = 1280, 736
CONF, IOU = 0.25, 0.6


def say(obj):
    sys.stdout.write(json.dumps(obj, default=lambda o: o.item() if hasattr(o, "item") else (o.tolist() if hasattr(o, "tolist") else str(o))) + "\n")
    sys.stdout.flush()


def nms(boxes, scores, thr):
    order = scores.argsort()[::-1]
    keep = []
    while order.size:
        i = order[0]
        keep.append(i)
        xx1 = np.maximum(boxes[i, 0], boxes[order[1:], 0])
        yy1 = np.maximum(boxes[i, 1], boxes[order[1:], 1])
        xx2 = np.minimum(boxes[i, 2], boxes[order[1:], 2])
        yy2 = np.minimum(boxes[i, 3], boxes[order[1:], 3])
        inter = np.clip(xx2 - xx1, 0, None) * np.clip(yy2 - yy1, 0, None)
        a = (boxes[i, 2] - boxes[i, 0]) * (boxes[i, 3] - boxes[i, 1])
        b = (boxes[order[1:], 2] - boxes[order[1:], 0]) * (boxes[order[1:], 3] - boxes[order[1:], 1])
        iou = inter / (a + b - inter + 1e-6)
        order = order[1:][iou < thr]
    return np.array(keep, dtype=int)


class Segmenter:
    def __init__(self, cache_dir, prefer=None):
        import openvino as ov
        core = ov.Core()
        try:
            os.makedirs(cache_dir, exist_ok=True)
            core.set_property({"CACHE_DIR": cache_dir})
        except Exception:
            pass
        model = core.read_model(MODEL)
        avail = core.available_devices
        order = [d for d in (prefer or ["NPU", "GPU", "CPU"]) if d == "CPU" or any(a.startswith(d) for a in avail)]
        self.device, self.compiled, errs = None, None, []
        dummy = np.zeros((1, 3, IH, IW), np.float32)
        for d in order:
            try:
                c = core.compile_model(model, d, {"PERFORMANCE_HINT": "LATENCY"})
                c([dummy])  # prova reale: alcune configurazioni compilano ma non eseguono
                self.compiled, self.device = c, d
                break
            except Exception as e:
                errs.append(f"{d}: {e}")
        if not self.compiled:
            raise RuntimeError("Nessun dispositivo disponibile: " + " | ".join(errs))
        self.errors = errs
        self.core, self.order, self.pose, self.pose_device = core, order, None, None
        self.out0 = self.compiled.outputs[0]
        self.out1 = self.compiled.outputs[1]
        # modello specifico per il calcio (Roboflow): giocatori, portiere, arbitro, palla
        self.fb, self.fb_device = None, None
        if os.path.isfile(FB_MODEL):
            fbm = core.read_model(FB_MODEL)
            for d in order:
                try:
                    c = core.compile_model(fbm, d, {"PERFORMANCE_HINT": "LATENCY"})
                    c([dummy])
                    self.fb, self.fb_device = c, d
                    break
                except Exception as e:
                    errs.append(f"calcio {d}: {e}")

    def detect_football(self, img):
        """Giocatori / portiere / arbitro / palla col modello per il calcio. Coordinate in pixel."""
        W, H = img.size
        r = min(IW / W, IH / H)
        nw, nh = int(round(W * r)), int(round(H * r))
        px, py = (IW - nw) // 2, (IH - nh) // 2
        canvas = Image.new("RGB", (IW, IH), (114, 114, 114))
        canvas.paste(img.resize((nw, nh), Image.BILINEAR), (px, py))
        x = np.asarray(canvas, np.float32).transpose(2, 0, 1)[None] / 255.0
        pred = np.asarray(self.fb([x])[self.fb.outputs[0]])[0].T      # N x (4 + 4 classi)
        cls = pred[:, 4:].argmax(1)
        sc = pred[:, 4:].max(1)
        out = []
        for c_, thr in ((0, 0.2), (1, 0.25), (2, 0.3), (3, 0.3)):
            k = (cls == c_) & (sc > thr)
            if not k.any():
                continue
            p = pred[k]
            b = np.stack([p[:, 0] - p[:, 2] / 2, p[:, 1] - p[:, 3] / 2, p[:, 0] + p[:, 2] / 2, p[:, 1] + p[:, 3] / 2], 1)
            keep = nms(b, sc[k], 0.5)
            for bb, s_ in zip(b[keep], sc[k][keep]):
                out.append((int(c_), float(s_), [(bb[0] - px) / r, (bb[1] - py) / r, (bb[2] - px) / r, (bb[3] - py) / r]))
        return out

    def detect(self, img):
        """Persone (con maschere) e palloni nel fotogramma. Coordinate in pixel dell'immagine."""
        W, H = img.size
        r = min(IW / W, IH / H)
        nw, nh = int(round(W * r)), int(round(H * r))
        px, py = (IW - nw) // 2, (IH - nh) // 2
        canvas = Image.new("RGB", (IW, IH), (114, 114, 114))
        canvas.paste(img.resize((nw, nh), Image.BILINEAR), (px, py))
        x = np.asarray(canvas, np.float32).transpose(2, 0, 1)[None] / 255.0
        res = self.compiled([x])
        pred = np.asarray(res[self.out0])[0].T          # N x 116
        protos = np.asarray(res[self.out1])[0]          # 32 x 184 x 320
        ph, pw = protos.shape[1:]

        def to_img(b):  # da coordinate del modello a pixel dell'immagine
            return np.stack([(b[:, 0] - px) / r, (b[:, 1] - py) / r, (b[:, 2] - px) / r, (b[:, 3] - py) / r], 1)

        def xyxy(p):
            return np.stack([p[:, 0] - p[:, 2] / 2, p[:, 1] - p[:, 3] / 2, p[:, 0] + p[:, 2] / 2, p[:, 1] + p[:, 3] / 2], 1)

        sc = pred[:, 4]
        k = sc > CONF
        pp, sc = pred[k], sc[k]
        boxes_m = np.zeros((0, 4))
        coef = np.zeros((0, 32))
        if len(pp):
            bm = xyxy(pp[:, :4])
            keep = nms(bm, sc, IOU)
            boxes_m, coef, sc = bm[keep], pp[keep, 84:116], sc[keep]
        masks = 1 / (1 + np.exp(-(coef @ protos.reshape(32, -1)))).reshape(-1, ph, pw) if len(coef) else np.zeros((0, ph, pw))
        sx, sy = pw / IW, ph / IH
        for i, b in enumerate(boxes_m):   # ogni maschera solo dentro il suo riquadro
            x1, y1 = max(0, int(np.floor(b[0] * sx)) - 1), max(0, int(np.floor(b[1] * sy)) - 1)
            x2, y2 = min(pw, int(np.ceil(b[2] * sx)) + 1), min(ph, int(np.ceil(b[3] * sy)) + 1)
            mm = np.zeros((ph, pw), np.float32)
            mm[y1:y2, x1:x2] = masks[i, y1:y2, x1:x2]
            masks[i] = mm
        # palloni (classe COCO 32 "sports ball")
        balls = []
        bs = pred[:, 4 + 32]
        kb = bs > 0.12
        if kb.any():
            bb = xyxy(pred[kb, :4])
            keepb = nms(bb, bs[kb], 0.5)
            for b, s_ in zip(to_img(bb[keepb]), bs[kb][keepb]):
                balls.append(((b[0] + b[2]) / 2, (b[1] + b[3]) / 2, max(1.0, (b[3] - b[1]) / 2), float(s_)))
        union = masks.max(0) if len(masks) else np.zeros((ph, pw), np.float32)

        def union_img(ow, oh):
            big = Image.fromarray((union * 255).astype(np.uint8)).resize((IW, IH), Image.BILINEAR)
            big = big.crop((px, py, px + nw, py + nh)).resize((ow, oh), Image.BILINEAR)
            return np.asarray(big, np.float32) / 255.0

        def inst(i):
            def crop(x1, y1, x2, y2):  # maschera dell'istanza i sul rettangolo (pixel immagine)
                mx1, my1 = (x1 * r + px) * sx, (y1 * r + py) * sy
                mx2, my2 = (x2 * r + px) * sx, (y2 * r + py) * sy
                a, b_ = int(max(0, np.floor(mx1))), int(max(0, np.floor(my1)))
                c, d = int(min(pw, np.ceil(mx2))), int(min(ph, np.ceil(my2)))
                if c <= a or d <= b_:
                    return None
                sub = masks[i, b_:d, a:c]
                return np.asarray(Image.fromarray((sub * 255).astype(np.uint8)).resize((x2 - x1, y2 - y1), Image.BILINEAR), np.float32) / 255.0
            return crop
        return {"boxes": to_img(boxes_m), "scores": sc, "balls": balls, "union": union_img, "inst": inst}

    def run(self, src, out, max_w=1280):
        img = Image.open(src).convert("RGB")
        W, H = img.size
        d = self.detect(img)
        ow, oh = int(round(W * min(max_w / W, 1.0))), int(round(H * min(max_w / W, 1.0)))
        a = np.clip((d["union"](ow, oh) - 0.38) / 0.22, 0, 1)            # bordi morbidi
        alpha = Image.fromarray((a * 255).astype(np.uint8))
        Image.merge("LA", (Image.new("L", alpha.size, 0), alpha)).save(out)  # trasparente fuori dai giocatori
        return int(len(d["boxes"]))

    def analyze(self, src):
        import field
        img = Image.open(src).convert("RGB")
        W, H = img.size
        d = self.detect(img)
        d["persons"] = (d["union"](W, H) > 0.4).astype(np.uint8)
        import cv2
        d["persons"] = cv2.dilate(d["persons"], np.ones((7, 7), np.uint8))
        bgr = np.asarray(img)[:, :, ::-1].copy()
        if self.fb is not None:
            fb = self.detect_football(img)
            people = [(c, s_, b) for c, s_, b in fb if c != 0]
            role = {1: "goalkeeper", 2: "player", 3: "referee"}
            d["boxes"] = np.array([b for _, _, b in people]).reshape(-1, 4)
            d["scores"] = np.array([s_ for _, s_, _ in people])
            d["roles"] = [role[c] for c, _, _ in people]
            d["inst"] = None
            d["balls"] = [((b[0] + b[2]) / 2, (b[1] + b[3]) / 2, max(1.0, (b[3] - b[1]) / 2), s_) for c, s_, b in fb if c == 0]
        res = field.analyze(bgr, d)
        res["model"] = "calcio" if self.fb is not None else "generico"
        return res


def iou(a, b):
    x1, y1, x2, y2 = max(a[0], b[0]), max(a[1], b[1]), min(a[2], b[2]), min(a[3], b[3])
    i = max(0.0, x2 - x1) * max(0.0, y2 - y1)
    u = (a[2] - a[0]) * (a[3] - a[1]) + (b[2] - b[0]) * (b[3] - b[1]) - i
    return i / u if u > 0 else 0.0


class Track:
    """Segue un riquadro da un fotogramma all'altro (sovrapposizione + vicinanza + velocità)."""

    def __init__(self, box):
        self.box = np.array(box, float)
        self.v = np.zeros(4)
        self.lost = 0

    def predict(self):
        return self.box + self.v

    def score(self, cand):
        p = self.predict()
        h = max(8.0, p[3] - p[1])
        cp = np.array([(p[0] + p[2]) / 2, p[3]])
        cc = np.array([(cand[0] + cand[2]) / 2, cand[3]])
        dist = np.linalg.norm(cp - cc) / h
        hr = (cand[3] - cand[1]) / h
        if dist > 0.9 + 0.25 * self.lost or hr < 0.5 or hr > 2.0:
            return None
        return iou(p, cand) - 0.35 * dist

    def update(self, cand):
        cand = np.array(cand, float)
        nv = cand - self.box
        self.v = 0.6 * self.v + 0.4 * nv
        self.box = cand
        self.lost = 0

    def coast(self):
        self.box = self.predict()
        self.v *= 0.8
        self.lost += 1


def pick_start(boxes, pt):
    """Riquadro del giocatore cliccato: quello che contiene il punto (il più piccolo) o il più vicino ai piedi."""
    x, y = pt
    inside = [b for b in boxes if b[0] <= x <= b[2] and b[1] <= y <= b[3] + 0.1 * (b[3] - b[1])]
    if inside:
        return min(inside, key=lambda b: (b[2] - b[0]) * (b[3] - b[1]))
    best, bd = None, 1e9
    for b in boxes:
        d = np.hypot((b[0] + b[2]) / 2 - x, b[3] - y) / max(8.0, b[3] - b[1])
        if d < bd:
            best, bd = b, d
    return best if bd < 1.2 else None


def assign(tracks, boxes):
    """Abbinamento goloso tra giocatori seguiti e riquadri trovati."""
    pairs = []
    for ti, t in enumerate(tracks):
        for bi, b in enumerate(boxes):
            s_ = t.score(b)
            if s_ is not None:
                pairs.append((s_, ti, bi))
    pairs.sort(reverse=True)
    used_t, used_b, res = set(), set(), {}
    for s_, ti, bi in pairs:
        if ti in used_t or bi in used_b:
            continue
        used_t.add(ti)
        used_b.add(bi)
        res[ti] = bi
    return res


def smooth(arr, k=2):
    a = np.array(arr, float)
    if len(a) < 3:
        return a
    out = a.copy()
    for i in range(len(a)):
        lo, hi = max(0, i - k), min(len(a), i + k + 1)
        out[i] = a[lo:hi].mean(0)
    return out


def people_boxes(seg, img, close=False):
    """Riquadri delle persone: modello calcio (riprese da partita) oppure modello generico (riprese ravvicinate)."""
    if seg.fb is not None and not close:
        fb = seg.detect_football(img)
        b = [bb for c, s_, bb in fb if c != 0]
        if b:
            return b, [(c, s_, bb) for c, s_, bb in fb if c == 0]
    d = seg.detect(img)
    return [list(map(float, b)) for b in d["boxes"]], [(0, bb[3], [bb[0] - bb[2], bb[1] - bb[2], bb[0] + bb[2], bb[1] + bb[2]]) for bb in d["balls"]]


def cmd_track(seg, frames, points):
    tracks, out, lost = None, [], []
    for fi, fp in enumerate(frames):
        img = Image.open(fp).convert("RGB")
        W, H = img.size
        boxes, _ = people_boxes(seg, img)
        if tracks is None:
            tracks = []
            for p in points:
                b = pick_start(boxes, (p[0] * W, p[1] * H))
                if b is None:   # nessun riquadro: parto da un riquadro stimato attorno al clic
                    h = H * 0.12
                    b = [p[0] * W - h * 0.2, p[1] * H - h, p[0] * W + h * 0.2, p[1] * H]
                tracks.append(Track(b))
            out = [[] for _ in tracks]
            lost = [0 for _ in tracks]
        else:
            m = assign(tracks, boxes)
            for ti, t in enumerate(tracks):
                if ti in m:
                    t.update(boxes[m[ti]])
                else:
                    t.coast()
                    lost[ti] += 1
        for ti, t in enumerate(tracks):
            b = t.box
            out[ti].append([(b[0] + b[2]) / 2 / W, b[3] / H, (b[2] - b[0]) / W * 0.6, b[1] / H, 0 if t.lost else 1])
    res = []
    for tr in out:
        a = smooth([r[:4] for r in tr], 2)
        res.append([[round(float(x), 5) for x in a[i]] + [tr[i][4]] for i in range(len(tr))])
    return res, lost


def load_pose(seg):
    if seg.pose is not None:
        return
    if not os.path.isfile(POSE_MODEL):
        raise RuntimeError("Modello della postura non installato")
    m = seg.core.read_model(POSE_MODEL)
    dummy = np.zeros((1, 3, PH, PW), np.float32)
    errs = []
    for d in ["GPU", "NPU", "CPU"]:
        if d != "CPU" and not any(a.startswith(d) for a in seg.core.available_devices):
            continue
        try:
            c = seg.core.compile_model(m, d, {"PERFORMANCE_HINT": "LATENCY"})
            c([dummy])
            seg.pose, seg.pose_device = c, d
            return
        except Exception as e:
            errs.append(f"{d}: {e}")
    raise RuntimeError("Postura non avviata: " + " | ".join(errs)[:300])


MEAN = np.array([123.675, 116.28, 103.53], np.float32)
STD = np.array([58.395, 57.12, 57.375], np.float32)


def pose_on(seg, rgb, box):
    """26 punti del corpo nel riquadro (RTMPose, decodifica SimCC). Coordinate in pixel + affidabilità."""
    import cv2
    x1, y1, x2, y2 = box
    cx, cy = (x1 + x2) / 2, (y1 + y2) / 2
    w, h = (x2 - x1) * 1.25, (y2 - y1) * 1.25
    if w > h * PW / PH:
        h = w * PH / PW
    else:
        w = h * PW / PH
    sx, sy = PW / w, PH / h
    M = np.array([[sx, 0, -(cx - w / 2) * sx], [0, sy, -(cy - h / 2) * sy]], np.float32)
    crop = cv2.warpAffine(rgb, M, (PW, PH), flags=cv2.INTER_LINEAR, borderValue=(0, 0, 0))
    x = ((crop.astype(np.float32) - MEAN) / STD).transpose(2, 0, 1)[None]
    r = seg.pose([x])
    sxv = np.asarray(r[seg.pose.outputs[0]])[0]
    syv = np.asarray(r[seg.pose.outputs[1]])[0]
    ix, iy = sxv.argmax(1), syv.argmax(1)
    vx, vy = sxv.max(1), syv.max(1)
    score = np.minimum(vx, vy)
    kx = ix / 2.0 / sx + (cx - w / 2)
    ky = iy / 2.0 / sy + (cy - h / 2)
    return np.stack([kx, ky, score], 1)


def cmd_gesture(seg, frames, point, want_ball=True, idx=0):
    """Postura + palla in ogni fotogramma. Il giocatore è cliccato nel fotogramma 'idx':
    lo seguo in avanti da lì e poi all'indietro fino all'inizio."""
    load_pose(seg)
    idx = min(max(0, int(idx)), len(frames) - 1)
    res = [None] * len(frames)
    W = H = 0
    start_box = None
    for order in (range(idx, len(frames)), range(idx - 1, -1, -1)):
        track = Track(start_box) if start_box is not None else None
        for fi in order:
            img = Image.open(frames[fi]).convert("RGB")
            W, H = img.size
            rgb = np.asarray(img)
            boxes, balls = people_boxes(seg, img, close=True)
            if seg.fb is not None and want_ball:
                balls = [x for x in seg.detect_football(img) if x[0] == 0] + balls
            if track is None:
                b = pick_start(boxes, (point[0] * W, point[1] * H))
                if b is None:
                    raise RuntimeError("Non trovo il giocatore cliccato: clicca proprio sopra di lui")
                track = Track(b)
                start_box = list(b)
            else:
                m = assign([track], boxes)
                if 0 in m:
                    track.update(boxes[m[0]])
                else:
                    track.coast()
            k = pose_on(seg, rgb, track.box)
            ball = None
            if balls:
                bx = track.box

                def bscore(x):
                    bb = x[2]
                    c = ((bb[0] + bb[2]) / 2, (bb[1] + bb[3]) / 2)
                    d = np.hypot(c[0] - (bx[0] + bx[2]) / 2, c[1] - (bx[1] + bx[3]) / 2) / max(8.0, bx[3] - bx[1])
                    return x[1] - 0.15 * d
                c_, s_, bb = max(balls, key=bscore)
                if s_ > 0.15:
                    ball = [round(((bb[0] + bb[2]) / 2) / W, 5), round(((bb[1] + bb[3]) / 2) / H, 5), round(max(2.0, (bb[2] - bb[0]) / 2) / W, 5), round(float(s_), 3)]
            b = track.box
            res[fi] = {"k": [[round(float(q[0] / W), 5), round(float(q[1] / H), 5), round(float(q[2]), 3)] for q in k],
                       "box": [round(float(b[0] / W), 5), round(float(b[1] / H), 5), round(float(b[2] / W), 5), round(float(b[3] / H), 5)],
                       "ok": track.lost == 0, "ball": ball}
    return res, W, H


def main():
    cache = sys.argv[1] if len(sys.argv) > 1 else os.path.join(HERE, "cache")
    prefer = sys.argv[2].split(",") if len(sys.argv) > 2 else None
    try:
        seg = Segmenter(cache, prefer)
    except Exception as e:
        say({"ready": False, "error": str(e)[:500]})
        return
    say({"ready": True, "device": seg.device, "football": seg.fb_device, "notes": seg.errors[:3]})
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            req = json.loads(line)
            t = time.time()
            if req.get("cmd") == "track":
                tr, lost = cmd_track(seg, req["frames"], req["points"])
                say({"id": req.get("id"), "ok": True, "tracks": tr, "lost": lost, "ms": int((time.time() - t) * 1000)})
                continue
            if req.get("cmd") == "gesture":
                fr, W, H = cmd_gesture(seg, req["frames"], req["point"], req.get("ball", True), req.get("idx", 0))
                say({"id": req.get("id"), "ok": True, "frames": fr, "w": W, "h": H, "device": seg.pose_device, "ms": int((time.time() - t) * 1000)})
                continue
            if req.get("cmd") == "analyze":
                r = seg.analyze(req["src"])
                say({"id": req.get("id"), "ok": True, "result": r, "ms": int((time.time() - t) * 1000)})
            else:
                n = seg.run(req["src"], req["out"])
                say({"id": req.get("id"), "ok": True, "count": n, "ms": int((time.time() - t) * 1000)})
        except Exception as e:
            say({"id": None if not isinstance(locals().get("req"), dict) else req.get("id"), "ok": False, "error": str(e)[:300]})


if __name__ == "__main__":
    main()
