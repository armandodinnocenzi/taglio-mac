# -*- coding: utf-8 -*-
"""
Analisi del campo per Taglio: giocatori in campo con colore maglia, palla, e calibrazione
automatica del campo (riconoscimento delle linee dell'area di rigore / area piccola) per misurare
le distanze in metri.

Sistema di riferimento del campo (metri): origine al centro della linea di porta,
x lungo la linea di porta, y verso il centro del campo.
"""
import numpy as np
import cv2

GOAL_HALF, GA_HALF, GA_D, PA_HALF, PA_D, PEN, ARC_R = 3.66, 9.16, 5.5, 20.16, 16.5, 11.0, 9.15
YS = [0.0, GA_D, PA_D]
XS = [-PA_HALF, -GA_HALF, GA_HALF, PA_HALF]


def _model_samples():
    pts = []
    grp = []

    def seg(a, b, n):
        g = len(set(grp))
        for t in np.linspace(0, 1, n):
            pts.append((a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t))
            grp.append(g)
    seg((-PA_HALF - 6, 0), (PA_HALF + 6, 0), 90)
    seg((-GA_HALF, GA_D), (GA_HALF, GA_D), 32)
    seg((-GA_HALF, 0), (-GA_HALF, GA_D), 12)
    seg((GA_HALF, 0), (GA_HALF, GA_D), 12)
    seg((-PA_HALF, PA_D), (PA_HALF, PA_D), 72)
    seg((-PA_HALF, 0), (-PA_HALF, PA_D), 36)
    seg((PA_HALF, 0), (PA_HALF, PA_D), 36)
    for a in np.linspace(0, np.pi, 70):
        x, y = ARC_R * np.cos(a), PEN + ARC_R * np.sin(a)
        if y > PA_D + 0.3:
            pts.append((x, y))
            grp.append(99)
    return np.array(pts, np.float64), np.array(grp)


DEBUG = []
MS, MS_G = _model_samples()
GROUPS = [np.where(MS_G == g)[0] for g in sorted(set(MS_G.tolist()))]
MS_H = np.vstack([MS.T, np.ones(len(MS))])          # 3 x P
PA_Q = np.array([[-PA_HALF, PA_HALF, -PA_HALF, PA_HALF], [0, 0, PA_D, PA_D], [1, 1, 1, 1]], np.float64)


def _k(n):
    return cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (n, n))


def field_masks(bgr):
    """Erba e area del campo (inviluppo convesso della zona verde più grande)."""
    h, w = bgr.shape[:2]
    hsv = cv2.cvtColor(bgr, cv2.COLOR_BGR2HSV)
    grass = cv2.inRange(hsv, (28, 35, 30), (95, 255, 255))
    g2 = cv2.morphologyEx(grass, cv2.MORPH_CLOSE, _k(max(5, w // 80)))
    cnts, _ = cv2.findContours(g2, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    field = np.zeros((h, w), np.uint8)
    ok = False
    if cnts:
        c = max(cnts, key=cv2.contourArea)
        if cv2.contourArea(c) > 0.12 * w * h:
            cv2.fillPoly(field, [cv2.convexHull(c)], 255)
            ok = True
    if not ok:
        field[:] = 255
    return hsv, grass, field, ok


def grass_ratio(grass, win):
    return cv2.boxFilter((grass > 0).astype(np.float32), -1, (win, win))


def line_mask(hsv, field, persons, grass=None):
    """Pixel delle linee bianche del campo: sottili, chiari e con erba tutto intorno
    (cosi' cartelloni pubblicitari, recinzioni e scritte non vengono presi per linee)."""
    h, w = hsv.shape[:2]
    V, S = hsv[..., 2], hsv[..., 1]
    k = max(9, (min(h, w) // 45) | 1)
    th = cv2.morphologyEx(V, cv2.MORPH_TOPHAT, cv2.getStructuringElement(cv2.MORPH_RECT, (k, k)))
    m = (th > 26) & (S < 120) & (field > 0) & (persons == 0)
    if grass is not None:
        m &= grass_ratio(grass, max(15, (w // 55) | 1)) > 0.45
    return m.astype(np.uint8) * 255


def _merge_lines(segs, diag):
    lines = []  # [theta, rho, length]
    for x1, y1, x2, y2 in segs:
        L = np.hypot(x2 - x1, y2 - y1)
        th = np.arctan2(x2 - x1, -(y2 - y1))          # angolo della normale
        if th < 0:
            th += np.pi
        if th >= np.pi:
            th -= np.pi
        rho = x1 * np.cos(th) + y1 * np.sin(th)
        for ln in lines:
            d = abs(ln[0] - th)
            d = min(d, np.pi - d)
            r2 = rho if abs(ln[0] - th) < np.pi / 2 else -rho
            if d < np.radians(2.5) and abs(ln[1] - r2) < 0.012 * diag:
                tot = ln[2] + L
                ln[1] = (ln[1] * ln[2] + r2 * L) / tot
                ln[2] = tot
                break
        else:
            lines.append([th, rho, L])
    lines.sort(key=lambda l: -l[2])
    return lines


def _two_families(lines):
    if len(lines) < 4:
        return None
    ang = np.array([l[0] for l in lines])
    wts = np.array([l[2] for l in lines])
    v = np.stack([np.cos(2 * ang), np.sin(2 * ang)], 1)
    c1 = v[0]
    c2 = v[np.argmin(v @ c1)]
    for _ in range(10):
        a = (v @ c1) >= (v @ c2)
        if a.all() or (~a).all():
            return None
        c1 = (v[a] * wts[a, None]).sum(0); c1 /= np.linalg.norm(c1) + 1e-9
        c2 = (v[~a] * wts[~a, None]).sum(0); c2 /= np.linalg.norm(c2) + 1e-9
    if c1 @ c2 > np.cos(np.radians(30)):   # famiglie troppo simili
        return None
    fa = [l for l, k in zip(lines, a) if k][:5]
    fb = [l for l, k in zip(lines, a) if not k][:5]
    if len(fa) < 2 or len(fb) < 2:
        return None
    return fa, fb


def _hom_line(l):
    th, rho = l[0], l[1]
    return np.array([np.cos(th), np.sin(th), -rho])


def _inter(l1, l2):
    p = np.cross(_hom_line(l1), _hom_line(l2))
    if abs(p[2]) < 1e-9:
        return None
    return p[:2] / p[2]


def calibrate(hsv, field, persons, field_ok, grass=None):
    """Cerca le linee dell'area e stima l'omografia campo(metri)->immagine(pixel)."""
    if not field_ok:
        return None
    h, w = hsv.shape[:2]
    lm = line_mask(hsv, field, persons, grass)
    if lm.sum() / 255 < 0.002 * w * h:
        return None
    segs = cv2.HoughLinesP(lm, 1, np.pi / 360, threshold=max(30, w // 40),
                           minLineLength=int(w * 0.04), maxLineGap=int(w * 0.012))
    if segs is None:
        return None
    lines = [l for l in _merge_lines(np.asarray(segs).reshape(-1, 4).astype(np.float64), np.hypot(w, h)) if l[2] > w * 0.06][:12]
    lines = lines[:7]
    if len(lines) < 4:
        return None

    def far_apart(l1, l2):   # linee parallele sul campo: non si incrociano dentro l'immagine
        p = _inter(l1, l2)
        return p is None or not (-0.1 * w < p[0] < 1.1 * w and -0.1 * h < p[1] < 1.1 * h)
    pairs = [(lines[i], lines[j]) for i in range(len(lines)) for j in range(len(lines)) if i != j and far_apart(lines[i], lines[j])]
    dil = cv2.dilate(lm, _k(max(3, w // 300)))
    fieldd = cv2.dilate(field, _k(15))
    ypairs = [(a, b) for i, a in enumerate(YS) for b in YS[i + 1:]]
    xpairs = [(a, b) for i, a in enumerate(XS) for b in XS[i + 1:]]
    hyps = []
    if True:
        for la, lb in pairs:
            for lc, ld in pairs:
                if lc is la or lc is lb or ld is la or ld is lb:
                    continue
                pts = [_inter(la, lc), _inter(la, ld), _inter(lb, lc), _inter(lb, ld)]
                if any(p is None for p in pts):
                    continue
                img = np.array(pts, np.float32)
                if np.abs(img).max() > 4 * max(w, h):
                    continue
                for ya, yb in ypairs:
                    for xa, xb in xpairs:
                        mod = np.array([(xa, ya), (xb, ya), (xa, yb), (xb, yb)], np.float32)
                        hyps.append((mod, img))
    if not hyps:
        return None
    best, best_s = None, 0
    Hs = []
    for mod, img in hyps:
        try:
            Hs.append(cv2.getPerspectiveTransform(mod, img))
        except cv2.error:
            Hs.append(None)
    for i0 in range(0, len(Hs), 1500):
        chunk = [(i, H) for i, H in enumerate(Hs[i0:i0 + 1500], i0) if H is not None]
        if not chunk:
            continue
        HH = np.stack([H for _, H in chunk])                    # N x 3 x 3
        P = HH @ MS_H                                            # N x 3 x P
        z = P[:, 2, :]
        ok = z > 1e-6
        u = np.where(ok, P[:, 0, :] / np.where(ok, z, 1), -1)
        v = np.where(ok, P[:, 1, :] / np.where(ok, z, 1), -1)
        inside = ok & (u >= 0) & (u < w) & (v >= 0) & (v < h)
        ui = np.clip(u, 0, w - 1).astype(np.int32)
        vi = np.clip(v, 0, h - 1).astype(np.int32)
        hit = inside & (dil[vi, ui] > 0)
        infield = inside & (fieldd[vi, ui] > 0)
        nin = inside.sum(1)
        nhit = hit.sum(1)
        frac = nhit / np.maximum(nin, 1)
        ffrac = infield.sum(1) / np.maximum(nin, 1)
        spread = np.where(nin > 1, np.where(inside, u, -1e9).max(1) - np.where(inside, u, 1e9).min(1), 0)
        # niente soluzioni "schiacciate": l'area di rigore deve avere una forma e una grandezza credibili
        Q = HH @ PA_Q                                            # N x 3 x 4
        qz = np.where(np.abs(Q[:, 2, :]) < 1e-9, 1e-9, Q[:, 2, :])
        qx, qy = Q[:, 0, :] / qz, Q[:, 1, :] / qz
        area = 0.5 * np.abs((qx[:, 0] * qy[:, 1] - qx[:, 1] * qy[:, 0]) + (qx[:, 1] * qy[:, 3] - qx[:, 3] * qy[:, 1])
                            + (qx[:, 3] * qy[:, 2] - qx[:, 2] * qy[:, 3]) + (qx[:, 2] * qy[:, 0] - qx[:, 0] * qy[:, 2]))
        depth = np.minimum(np.hypot(qx[:, 2] - qx[:, 0], qy[:, 2] - qy[:, 0]), np.hypot(qx[:, 3] - qx[:, 1], qy[:, 3] - qy[:, 1]))
        sane = (area > 0.006 * w * h) & (depth > 0.025 * h) & (Q[:, 2, :] > 0).all(1)
        # le linee trovate devono essere almeno 3 diverse del modello (non tutti i punti su una sola riga)
        ngroups = sum((hit[:, gi].sum(1) >= 6).astype(int) for gi in GROUPS)
        score = sane * (ngroups >= 3) * (nhit - 1.5 * (nin - nhit)) * (ffrac > 0.8) * (nin >= 60) * (spread > 0.18 * w) * (frac > 0.3)
        k = int(np.argmax(score))
        if score[k] > best_s:
            best_s, best = score[k], chunk[k][1]
    if best is None:
        return None
    H = best
    if DEBUG:
        DEBUG.append(('pre', best.copy(), best_s))
    # rifinitura: punti del modello agganciati ai pixel di linea più vicini
    ys, xs = np.nonzero(lm)
    if len(xs) > 50:
        for _ in range(2):
            P = H @ MS_H
            uv = (P[:2] / P[2]).T
            src, dst = [], []
            r = max(4, w // 250)
            for (mx, my), (u, v) in zip(MS, uv):
                if not (r <= u < w - r and r <= v < h - r):
                    continue
                win = lm[int(v) - r:int(v) + r + 1, int(u) - r:int(u) + r + 1]
                yy, xx = np.nonzero(win)
                if len(xx) < 2:
                    continue
                src.append((mx, my))
                dst.append((u - r + xx.mean(), v - r + yy.mean()))
            if len(src) < 25:
                break
            H2, inl = cv2.findHomography(np.float32(src), np.float32(dst), cv2.RANSAC, max(2.0, w / 600))
            if H2 is None:
                break
            H = H2
    P = H @ MS_H
    uv = (P[:2] / P[2]).T
    inside = (uv[:, 0] >= 0) & (uv[:, 0] < w) & (uv[:, 1] >= 0) & (uv[:, 1] < h)
    ui, vi = np.clip(uv[:, 0], 0, w - 1).astype(int), np.clip(uv[:, 1], 0, h - 1).astype(int)
    conf = float(((dil[vi, ui] > 0) & inside).sum() / max(1, inside.sum()))
    if conf < 0.6:
        return None
    # normalizzazione: immagine in coordinate 0..1
    S = np.diag([1.0 / w, 1.0 / h, 1.0])
    Hn = S @ H
    return {"H": (Hn / Hn[2, 2]).tolist(), "conf": round(conf, 3)}


# ---------------------------------------------------------------------------
# Calibrazione con il modello dei punti fissi del campo (32 punti, schema Roboflow)
# ---------------------------------------------------------------------------
KP_LEFT = {2: (-PA_HALF, 0), 3: (-GA_HALF, 0), 4: (GA_HALF, 0), 5: (PA_HALF, 0), 7: (-GA_HALF, GA_D), 8: (GA_HALF, GA_D),
           9: (0, PEN), 10: (-PA_HALF, PA_D), 11: (-GA_HALF, PA_D), 12: (GA_HALF, PA_D), 13: (PA_HALF, PA_D)}
KP_RIGHT = {26: (-PA_HALF, 0), 27: (-GA_HALF, 0), 28: (GA_HALF, 0), 29: (PA_HALF, 0), 23: (-GA_HALF, GA_D), 24: (GA_HALF, GA_D),
            22: (0, PEN), 18: (-PA_HALF, PA_D), 19: (-GA_HALF, PA_D), 20: (GA_HALF, PA_D), 21: (PA_HALF, PA_D)}


def _snap_refine(H, lm, anchors, w, h, radii):
    """Aggancia le linee del modello ai pixel bianchi vicini, tenendo fermi i punti riconosciuti (anchors)."""
    for r in radii:
        P = H @ MS_H
        uv = (P[:2] / P[2]).T
        src, dst = [], []
        for (mx, my), (u, v) in zip(MS, uv):
            if not (r <= u < w - r and r <= v < h - r) or not np.isfinite(u + v):
                continue
            win = lm[int(v) - r:int(v) + r + 1, int(u) - r:int(u) + r + 1]
            yy, xx = np.nonzero(win)
            if len(xx) < 2:
                continue
            d2 = (xx - r) ** 2 + (yy - r) ** 2                   # pixel di linea più vicini
            k = d2 <= np.percentile(d2, 30)
            src.append((mx, my))
            dst.append((u - r + xx[k].mean(), v - r + yy[k].mean()))
        for (m, q) in anchors:
            for _ in range(6):
                src.append(m)
                dst.append(q)
        if len(src) < 20:
            break
        H2, _ = cv2.findHomography(np.float32(src), np.float32(dst), cv2.RANSAC, max(2.0, r * 0.6))
        if H2 is None:
            break
        H = H2
    return H


def calibrate_kp(kp_xy, kp_conf, hsv, field, persons, grass, min_conf=0.5):
    h, w = hsv.shape[:2]
    if kp_xy is None:
        return None
    sl = sum(kp_conf[i - 1] for i in KP_LEFT)
    sr = sum(kp_conf[i - 1] for i in KP_RIGHT)
    side = KP_LEFT if sl >= sr else KP_RIGHT
    lm = line_mask(hsv, field, persons, grass)
    near = cv2.dilate(lm, _k(max(5, (w // 120) | 1)))
    # tengo solo i punti che cadono davvero su una linea bianca: il modello "immagina" anche
    # i punti fuori inquadratura o nascosti, e quelli spostano tutto
    pairs = []
    for i in side:
        if kp_conf[i - 1] < min_conf:
            continue
        x, y = float(kp_xy[i - 1][0]), float(kp_xy[i - 1][1])
        if not (0 <= x < w and 0 <= y < h):
            continue
        if near[int(y), int(x)] == 0:
            continue
        pairs.append((side[i], (x, y)))
    if len(pairs) < 4:
        return None
    src = np.float32([p[0] for p in pairs])
    dst = np.float32([p[1] for p in pairs])
    H, inl = cv2.findHomography(src, dst, cv2.RANSAC, max(6.0, w * 0.015))
    if H is None or inl is None or inl.sum() < 4:
        return None
    anchors = [pairs[i] for i in range(len(pairs)) if inl[i]]
    if lm.sum() / 255 > 0.0005 * w * h:
        H = _snap_refine(H, lm, anchors, w, h, [max(6, w // 90), max(4, w // 200), max(3, w // 320)])
    # controllo: le linee del modello cadono su linee bianche vere? i punti riconosciuti restano al loro posto?
    dil = cv2.dilate(lm, _k(max(3, w // 300)))
    P = H @ MS_H
    uv = (P[:2] / P[2]).T
    inside = (P[2] > 0) & (uv[:, 0] >= 0) & (uv[:, 0] < w) & (uv[:, 1] >= 0) & (uv[:, 1] < h)
    ui, vi = np.clip(uv[:, 0], 0, w - 1).astype(int), np.clip(uv[:, 1], 0, h - 1).astype(int)
    line_conf = float(((dil[vi, ui] > 0) & inside).sum() / max(1, inside.sum()))
    err = []
    for m, q in anchors:
        a = H @ np.array([m[0], m[1], 1.0])
        err.append(np.hypot(a[0] / a[2] - q[0], a[1] / a[2] - q[1]))
    kp_err = float(np.median(err)) / w
    if kp_err > 0.02:
        return None
    S = np.diag([1.0 / w, 1.0 / h, 1.0])
    Hn = S @ H
    return {"H": (Hn / Hn[2, 2]).tolist(), "conf": round(line_conf, 3), "points": len(anchors),
            "kp_err": round(kp_err, 4), "source": "ai"}


def jersey_color(bgr, hsv, box, inst):
    x1, y1, x2, y2 = box
    bw, bh = x2 - x1, y2 - y1
    rx1, rx2 = int(x1 + bw * 0.22), int(x2 - bw * 0.22)
    ry1, ry2 = int(y1 + bh * 0.17), int(y1 + bh * 0.47)
    h, w = bgr.shape[:2]
    rx1, rx2, ry1, ry2 = max(0, rx1), min(w, max(rx1 + 1, rx2)), max(0, ry1), min(h, max(ry1 + 1, ry2))
    pix = bgr[ry1:ry2, rx1:rx2].reshape(-1, 3)
    hv = hsv[ry1:ry2, rx1:rx2].reshape(-1, 3)
    keep = ~((hv[:, 0] >= 28) & (hv[:, 0] <= 95) & (hv[:, 1] >= 35))          # niente erba
    if inst is not None:
        im = inst(rx1, ry1, rx2, ry2)
        if im is not None and im.size == len(keep):
            keep &= im.reshape(-1) > 0.5
    pix = pix[keep]
    if len(pix) < 6:
        return None
    lab = cv2.cvtColor(pix.reshape(-1, 1, 3).astype(np.uint8), cv2.COLOR_BGR2LAB).reshape(-1, 3).astype(np.float32)
    return np.median(lab, 0)


def lab_to_hex(lab):
    bgr = cv2.cvtColor(np.uint8([[np.clip(lab, 0, 255)]]), cv2.COLOR_LAB2BGR)[0, 0]
    hsv = cv2.cvtColor(np.uint8([[bgr]]), cv2.COLOR_BGR2HSV)[0, 0].astype(int)
    # più vivo e leggibile sul prato
    hsv[1] = min(255, int(hsv[1] * 1.25))
    hsv[2] = max(125, min(255, int(hsv[2] * 1.2)))
    b, g, r = cv2.cvtColor(np.uint8([[hsv]]), cv2.COLOR_HSV2BGR)[0, 0]
    return "#%02x%02x%02x" % (r, g, b)


def analyze(bgr, det):
    """det: boxes (N,4) in pixel, scores, inst(i) -> funzione maschera, persons (maschera persone),
    balls [(x,y,r,score)]"""
    h, w = bgr.shape[:2]
    hsv, grass, field, field_ok = field_masks(bgr)
    fieldd = cv2.dilate(field, _k(max(9, w // 60)))
    players = []
    labs = []
    for i, b in enumerate(det["boxes"]):
        x1, y1, x2, y2 = [float(t) for t in b]
        fx, fy = (x1 + x2) / 2, y2
        inside = fieldd[min(h - 1, max(0, int(fy))), min(w - 1, max(0, int(fx)))] > 0
        if field_ok and not inside:
            continue
        if (y2 - y1) < h * 0.025:
            continue
        lab = jersey_color(bgr, hsv, (x1, y1, x2, y2), det["inst"](i) if det.get("inst") else None)
        players.append({"fx": fx / w, "fy": fy / h, "bw": (x2 - x1) / w, "bh": (y2 - y1) / h,
                        "score": float(det["scores"][i]), "role": (det.get("roles") or [])[i] if det.get("roles") else "player"})
        labs.append(lab)
    # squadre: raggruppo i colori simili (stessa maglia -> stesso colore esatto)
    valid = [k for k, l in enumerate(labs) if l is not None and players[k].get("role") == "player"]
    if len(valid) >= 3:
        X = np.float32([labs[k] for k in valid])
        K = 2 if det.get("roles") else min(3, len(valid))   # col modello calcio: solo le due squadre
        _, lbl, cen = cv2.kmeans(X, K, None, (cv2.TERM_CRITERIA_EPS + cv2.TERM_CRITERIA_MAX_ITER, 30, 0.5), 5,
                                 cv2.KMEANS_PP_CENTERS)
        for k, c in zip(valid, lbl.ravel()):
            if det.get("roles") or np.linalg.norm(labs[k] - cen[c]) < 28:
                labs[k] = cen[c]
            players[k]["team"] = int(c)
    for k, p in enumerate(players):
        p["color"] = lab_to_hex(labs[k]) if labs[k] is not None else "#ffffff"
    ball = None
    for (bx, by, br, bs) in sorted(det.get("balls", []), key=lambda t: -t[3]):
        if field_ok and not fieldd[min(h - 1, int(by)), min(w - 1, int(bx))]:
            continue
        ball = {"x": bx / w, "y": (by + br) / h, "cx": bx / w, "cy": by / h, "r": br / h, "score": round(bs, 3)}
        break
    calib = calibrate(hsv, field, det["persons"], field_ok, grass)
    return {"players": players, "ball": ball, "calib": calib, "field": bool(field_ok), "size": [w, h]}
