# -*- coding: utf-8 -*-
"""
Taglio - visualizzatore ed editor video locale per Windows (Intel Quick Sync).

Uso:
    Taglio.exe "C:\\percorso\\video.mp4"   -> apre il Visualizzatore su quel file
    Taglio.exe --viewer                   -> Visualizzatore vuoto
    Taglio.exe --editor [video]           -> Editor

Avvia un piccolo server solo su 127.0.0.1 e apre l'interfaccia in una finestra
di Microsoft Edge (modalita' app). La riproduzione usa la decodifica hardware
del browser (GPU); conversioni ed esportazioni usano FFmpeg con Intel QSV.
Nessuna connessione a internet richiesta.
"""
import base64
import glob
import hashlib
import json
import os
import re
import secrets
import shutil
import socket
import subprocess
import sys
import threading
import time
import traceback
import urllib.parse
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

APP_NAME = "Taglio"
FROZEN = getattr(sys, "frozen", False)
APP_DIR = os.path.dirname(os.path.abspath(sys.executable if FROZEN else __file__))
RES_DIR = getattr(sys, "_MEIPASS", APP_DIR)
WEB_DIR = os.path.join(RES_DIR, "web")
IS_WIN = os.name == "nt"
IS_MAC = sys.platform == "darwin"
HWACCEL = IS_WIN or IS_MAC              # decodifica con la scheda grafica (Intel QSV / Apple VideoToolbox)
NO_WINDOW = 0x08000000 if IS_WIN else 0
if IS_MAC:
    DATA_DIR = os.path.join(os.path.expanduser("~"), "Library", "Application Support", "Taglio")
else:
    DATA_DIR = os.path.join(os.environ.get("LOCALAPPDATA") or os.path.expanduser("~"), "TaglioVideo")
CACHE_DIR = os.path.join(DATA_DIR, "cache")
PROJ_DIR = os.path.join(DATA_DIR, "progetti")
ASSET_DIR = os.path.join(DATA_DIR, "immagini")
for _d in (DATA_DIR, CACHE_DIR, PROJ_DIR, ASSET_DIR):
    os.makedirs(_d, exist_ok=True)

LOG_PATH = os.path.join(DATA_DIR, "log.txt")
TOKEN = secrets.token_urlsafe(16)

VIDEO_EXT = {
    ".mp4", ".m4v", ".mov", ".qt", ".mkv", ".webm", ".avi", ".wmv", ".asf", ".flv", ".f4v",
    ".mts", ".m2ts", ".ts", ".m2t", ".tts", ".mpg", ".mpeg", ".mpe", ".m1v", ".m2v", ".vob", ".mod", ".tod",
    ".3gp", ".3g2", ".ogv", ".ogg", ".mxf", ".dv", ".divx", ".xvid", ".rm", ".rmvb", ".y4m",
    ".h264", ".264", ".h265", ".265", ".hevc", ".avc", ".ivf", ".nut", ".lrv", ".insv", ".gif", ".mjpeg", ".mjpg",
}
IMAGE_EXT_BROWSER = {".png", ".jpg", ".jpeg", ".jfif", ".webp", ".gif", ".bmp", ".avif", ".svg", ".ico"}
IMAGE_EXT_CONVERT = {".tif", ".tiff", ".heic", ".heif", ".tga", ".dds", ".jxl", ".jp2", ".ppm", ".pgm", ".exr", ".psd"}
DIRECT_EXT = {".mp4", ".m4v", ".mov", ".qt", ".webm"}
BROWSER_AUDIO = {"aac", "mp3", "opus", "vorbis", "flac"}


def log(*a):
    msg = time.strftime("%Y-%m-%d %H:%M:%S ") + " ".join(str(x) for x in a)
    try:
        with open(LOG_PATH, "a", encoding="utf-8") as f:
            f.write(msg + "\n")
    except Exception:
        pass
    if sys.stdout:
        try:
            print(msg, flush=True)
        except Exception:
            pass


# ----------------------------------------------------------------------------
# FFmpeg
# ----------------------------------------------------------------------------
def find_tool(name):
    exe = name + (".exe" if IS_WIN else "")
    cands = [os.path.join(RES_DIR, "bin", exe), os.path.join(APP_DIR, "ffmpeg", "bin", exe), os.path.join(APP_DIR, "ffmpeg", exe), os.path.join(APP_DIR, exe)]
    if IS_MAC:
        cands += [os.path.join("/opt/homebrew/bin", exe), os.path.join("/usr/local/bin", exe)]
    w = shutil.which(name)
    if w:
        cands.append(w)
    la = os.environ.get("LOCALAPPDATA", "")
    if la:
        cands.append(os.path.join(la, "Microsoft", "WinGet", "Links", exe))
        cands += sorted(glob.glob(os.path.join(la, "Microsoft", "WinGet", "Packages", "Gyan.FFmpeg*", "*", "bin", exe)), reverse=True)
        cands += sorted(glob.glob(os.path.join(la, "Microsoft", "WinGet", "Packages", "*FFmpeg*", "*", "bin", exe)), reverse=True)
    for pf in (os.environ.get("ProgramFiles"), os.environ.get("ProgramFiles(x86)"), "C:\\"):
        if pf:
            cands.append(os.path.join(pf, "ffmpeg", "bin", exe))
    for c in cands:
        if c and os.path.isfile(c):
            return c
    return None


FFMPEG = find_tool("ffmpeg")
FFPROBE = find_tool("ffprobe")


def run(cmd, timeout=None):
    return subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace",
                          stdin=subprocess.DEVNULL, timeout=timeout, creationflags=NO_WINDOW)


CAPS = {"ready": False, "ffmpeg": FFMPEG, "gpu": False, "h264": None, "hevc": None, "av1": None,
        "tonemap": False, "gpu_name": None}


def detect_caps():
    if not FFMPEG:
        CAPS["ready"] = True
        return
    try:
        encs = run([FFMPEG, "-hide_banner", "-encoders"], 20).stdout
        filts = run([FFMPEG, "-hide_banner", "-filters"], 20).stdout
    except Exception as e:
        log("detect error", e)
        CAPS["ready"] = True
        return
    CAPS["tonemap"] = " zscale " in filts and " tonemap " in filts

    def has(enc):
        return re.search(r"\s" + re.escape(enc) + r"\s", encs) is not None

    def works(enc):
        if not has(enc):
            return False
        try:
            r = run([FFMPEG, "-hide_banner", "-loglevel", "error", "-f", "lavfi", "-i",
                     "color=black:s=640x360:d=0.3", "-vf", "format=nv12", "-c:v", enc, "-f", "null", "-"], 30)
            return r.returncode == 0
        except Exception:
            return False

    hwset = (("h264", "h264_videotoolbox", "libx264"), ("hevc", "hevc_videotoolbox", "libx265"), ("av1", None, None)) if IS_MAC else \
        (("h264", "h264_qsv", "libx264"), ("hevc", "hevc_qsv", "libx265"), ("av1", "av1_qsv", None))
    for key, hw, sw in hwset:
        if hw and works(hw):
            CAPS[key] = hw
            CAPS["gpu"] = True
        elif sw and has(sw):
            CAPS[key] = sw
    if not CAPS["h264"]:
        CAPS["h264"] = "mpeg4"
    if IS_WIN:
        try:
            r = run(["powershell", "-NoProfile", "-Command",
                     "(Get-CimInstance Win32_VideoController | Select-Object -ExpandProperty Name) -join ', '"], 15)
            CAPS["gpu_name"] = r.stdout.strip() or None
        except Exception:
            pass
    if IS_MAC:
        CAPS["gpu_name"] = "Apple"
    CAPS["ready"] = True
    log("caps", CAPS)


def parse_rate(s):
    try:
        if "/" in s:
            a, b = s.split("/")
            a, b = float(a), float(b)
            return a / b if b else 0.0
        return float(s)
    except Exception:
        return 0.0


PROBE_CACHE = {}


def probe(path):
    if not FFPROBE:
        raise RuntimeError("FFmpeg non installato: esegui installa.bat")
    if not os.path.isfile(path):
        raise RuntimeError("File non trovato")
    key = file_key(path)
    if key in PROBE_CACHE:
        return dict(PROBE_CACHE[key])
    r = run([FFPROBE, "-v", "error", "-print_format", "json", "-show_streams", "-show_format", path], 90)
    if r.returncode != 0:
        raise RuntimeError("Impossibile leggere il file: " + r.stderr.strip()[-300:])
    j = json.loads(r.stdout or "{}")
    v = next((s for s in j.get("streams", []) if s.get("codec_type") == "video"
              and not (s.get("disposition") or {}).get("attached_pic")), None)
    a = next((s for s in j.get("streams", []) if s.get("codec_type") == "audio"), None)
    if not v:
        raise RuntimeError("Nessuna traccia video nel file")
    w, h = int(v.get("width") or 0), int(v.get("height") or 0)
    # pixel aspect ratio (DV, vecchie videocamere, DVD)
    sar = v.get("sample_aspect_ratio") or "1:1"
    try:
        sn, sd = [int(x) for x in sar.split(":")]
        if sn > 0 and sd > 0 and sn != sd:
            w = int(round(w * sn / sd / 2.0)) * 2
    except Exception:
        pass
    rot = 0
    for sd_ in v.get("side_data_list") or []:
        if "rotation" in sd_:
            try:
                rot = int(float(sd_["rotation"]))
            except Exception:
                pass
    if not rot:
        try:
            rot = int((v.get("tags") or {}).get("rotate", 0))
        except Exception:
            rot = 0
    if abs(rot) % 180 == 90:
        w, h = h, w
    fps_str = v.get("avg_frame_rate") or v.get("r_frame_rate") or "30/1"
    fps = parse_rate(fps_str)
    if fps <= 0 or fps > 240:
        fps_str = v.get("r_frame_rate") or "30/1"
        fps = parse_rate(fps_str)
    if fps <= 0 or fps > 240:
        fps_str, fps = "30/1", 30.0
    dur = 0.0
    for src in (j.get("format", {}).get("duration"), v.get("duration")):
        try:
            dur = float(src)
            if dur > 0:
                break
        except Exception:
            pass
    trc = v.get("color_transfer") or ""
    info = {
        "path": path,
        "name": os.path.basename(path),
        "size": os.path.getsize(path),
        "duration": dur,
        "width": w, "height": h,
        "fps": fps, "fps_str": fps_str,
        "vcodec": v.get("codec_name"),
        "acodec": a.get("codec_name") if a else None,
        "pix_fmt": v.get("pix_fmt") or "",
        "hdr": trc in ("arib-std-b67", "smpte2084"),
        "interlaced": (v.get("field_order") or "progressive") in ("tt", "bb", "tb", "bt"),
        "has_audio": a is not None,
        "bitrate": int(j.get("format", {}).get("bit_rate") or 0),
        "format": j.get("format", {}).get("format_long_name", ""),
    }
    info["mode"] = classify(info)
    PROBE_CACHE[key] = dict(info)
    return info


def classify(info):
    """direct = il browser lo riproduce cosi' com'e'; remux = basta cambiare contenitore (secondi);
    transcode = va convertito (Quick Sync)."""
    vc, pf = info["vcodec"], info["pix_fmt"]
    ext = os.path.splitext(info["path"])[1].lower()
    v_ok = ((vc == "h264" and pf in ("yuv420p", "yuvj420p"))
            or (vc == "hevc" and pf in ("yuv420p", "yuvj420p", "yuv420p10le"))
            or (vc in ("vp8", "vp9", "av1") and pf in ("yuv420p", "yuv420p10le")))
    if info["interlaced"]:
        v_ok = False
    a_ok = (not info["has_audio"]) or info["acodec"] in BROWSER_AUDIO
    if v_ok and a_ok and ext in DIRECT_EXT:
        return "direct"
    if v_ok:
        return "remux"
    return "transcode"


def file_key(path):
    if str(path).startswith("seq:"):          # progetto con più clip: chiave fissa dal suo nome interno
        return hashlib.sha1(str(path).encode("utf-8", "replace")).hexdigest()[:20]
    try:
        st = os.stat(path)
        raw = f"{os.path.abspath(path)}|{st.st_size}|{int(st.st_mtime)}"
    except Exception:
        raw = os.path.abspath(path)
    return hashlib.sha1(raw.encode("utf-8", "replace")).hexdigest()[:20]


# ----------------------------------------------------------------------------
# Job in background (due code: esportazioni e conversioni per la visione)
# ----------------------------------------------------------------------------
BPP = {"h264": 0.11, "hevc": 0.065, "av1": 0.055}
QUALITY = {"alta": 1.6, "normale": 1.0, "leggera": 0.55}
JOBS = {}
JOB_ORDER = []
JOB_LOCK = threading.Lock()
QUEUES = {"export": [], "prep": []}
EVENTS = {"export": threading.Event(), "prep": threading.Event()}


def new_job(kind, label, payload):
    jid = secrets.token_hex(6)
    job = {"id": jid, "kind": kind, "label": label, "status": "in coda", "progress": 0.0,
           "speed": "", "error": None, "out": payload.get("out"), "payload": payload,
           "created": time.time(), "encoder": None, "proc": None, "cancel": False}
    q = "export" if kind == "export" else "prep"
    with JOB_LOCK:
        JOBS[jid] = job
        JOB_ORDER.append(jid)
        QUEUES[q].append(jid)
    EVENTS[q].set()
    return job


def public_job(j):
    return {k: j[k] for k in ("id", "kind", "label", "status", "progress", "speed", "error", "out", "encoder")}


def jobs_running(kind=None):
    with JOB_LOCK:
        return any(j["status"] in ("in coda", "in corso") and (kind is None or j["kind"] == kind)
                   for j in JOBS.values())


def run_ffmpeg_job(job, cmd, total):
    log("RUN", " ".join(cmd))
    proc = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                            encoding="utf-8", errors="replace", creationflags=NO_WINDOW)
    job["proc"] = proc
    err_tail = []

    def read_err():
        for line in proc.stderr:
            err_tail.append(line.rstrip())
            if len(err_tail) > 80:
                del err_tail[:30]

    t = threading.Thread(target=read_err, daemon=True)
    t.start()
    for line in proc.stdout:
        line = line.strip()
        if line.startswith("out_time_us=") or line.startswith("out_time_ms="):
            try:
                us = int(line.split("=", 1)[1])
                if total > 0:
                    job["progress"] = max(0.0, min(0.999, us / 1e6 / total))
            except ValueError:
                pass
        elif line.startswith("speed="):
            job["speed"] = line.split("=", 1)[1].strip()
    proc.wait()
    t.join(timeout=2)
    job["proc"] = None
    return proc.returncode, "\n".join(err_tail[-15:])


def unique_path(p):
    if not os.path.exists(p):
        return p
    base, ext = os.path.splitext(p)
    i = 2
    while os.path.exists(f"{base}_{i}{ext}"):
        i += 1
    return f"{base}_{i}{ext}"


def sw_fallback(enc):
    return {"h264_qsv": "libx264", "hevc_qsv": "libx265", "av1_qsv": None,
            "h264_videotoolbox": "libx264", "hevc_videotoolbox": "libx265"}.get(enc)


def enc_args(encoder, br):
    hw = encoder.endswith("_qsv")
    a = ["-c:v", encoder]
    if hw:
        a += ["-preset", "medium", "-b:v", str(br), "-maxrate", str(int(br * 1.5)), "-bufsize", str(br * 2)]
    elif encoder.endswith("_videotoolbox"):
        a += ["-b:v", str(br), "-maxrate", str(int(br * 1.5)), "-bufsize", str(br * 2), "-allow_sw", "1", "-realtime", "0"]
    elif encoder in ("libx264", "libx265"):
        a += ["-preset", "veryfast" if encoder == "libx264" else "fast",
              "-b:v", str(br), "-maxrate", str(int(br * 1.5)), "-bufsize", str(br * 2)]
    else:
        a += ["-b:v", str(br)]
    if encoder.startswith("hevc") or encoder == "libx265":
        a += ["-tag:v", "hvc1"]
    return a


def video_bitrate(w, h, fps, codec, quality):
    fps = min(max(fps, 24), 60)
    b = w * h * fps * BPP.get(codec, 0.11) * QUALITY.get(quality, 1.0)
    return int(max(b, 400_000))


def out_dims(info, height):
    sw, sh = info["width"], info["height"]
    oh = sh if not height else min(int(height), sh)
    oh -= oh % 2
    ow = int(round(oh * sw / sh / 2.0)) * 2
    return ow, oh


def pre_filters(info):
    """deinterlacciamento, correzione pixel non quadrati e HDR->SDR"""
    f = ""
    if info.get("interlaced"):
        f += ",bwdif=mode=send_frame"
    if info.get("hdr") and CAPS["tonemap"]:
        f += (",zscale=t=linear:npl=100,format=gbrpf32le,zscale=p=bt709,"
              "tonemap=hable:desat=0,zscale=t=bt709:m=bt709:r=tv")
    return f


def asset_file(aid):
    if not re.fullmatch(r"[A-Za-z0-9_-]{6,40}\.(png|jpg|jpeg|webp|gif|bmp|avif|svg|ico)", aid or ""):
        return None
    p = os.path.join(ASSET_DIR, aid)
    return p if os.path.isfile(p) else None


def seq_dir(sid):
    if not re.fullmatch(r"tmpseq[A-Za-z0-9]{6,30}", sid or ""):
        return None
    p = os.path.join(ASSET_DIR, sid)
    return p if os.path.isdir(p) else None


def build_pieces(info, segs, freezes, overlays, bounds=None):
    """Trasforma tratti tenuti + fermi immagine + effetti nella sequenza finale di pezzi.
    bounds: inizi delle clip successive (progetto con più video): un tratto non le scavalca mai."""
    half = 0.5 / info["fps"]
    segs = sorted(segs, key=lambda s: s["start"])
    if bounds:
        cut = []
        for s in segs:
            a = s["start"]
            for bd in sorted(bounds):
                if a + half < bd < s["end"] - half:
                    cut.append({**s, "start": a, "end": bd})
                    a = bd
            cut.append({**s, "start": a, "end": s["end"]})
        segs = cut
    freezes = sorted(freezes or [], key=lambda f: f["t"])
    used = set()
    pieces = []
    for s in segs:
        z = dict(z=float(s.get("z") or 1), cx=float(s.get("cx", .5)), cy=float(s.get("cy", .5)))
        cur = s["start"]
        for i, f in enumerate(freezes):
            if i in used or not (s["start"] - half <= f["t"] <= s["end"] + half):
                continue
            used.add(i)
            t = min(max(f["t"], s["start"]), s["end"])
            if t - cur > half:
                pieces.append(dict(kind="clip", a=cur, b=t, **z))
            pieces.append(dict(kind="freeze", t=t, d=max(0.1, float(f.get("d") or 2)), png=f.get("png"), **z))
            cur = t
        if s["end"] - cur > half:
            pieces.append(dict(kind="clip", a=cur, b=s["end"], **z))
    # effetti a intervallo
    for p in pieces:
        p["ovs"] = []
        for o in overlays or []:
            if o.get("seq"):
                d = seq_dir(o["seq"])
                if not d:
                    continue
                fps_o = float(o.get("fps") or info["fps"])
                n = int(o.get("n") or 0)
                t0 = float(o.get("t0", o["a"]))        # tempo del primo fotogramma della sequenza
                if p["kind"] == "clip":
                    lo, hi = max(o["a"], p["a"]), min(o["b"], p["b"])
                    if hi - lo > 0.01:
                        p["ovs"].append({"seq": d, "fps": fps_o, "skip": max(0.0, p["a"] - t0),
                                         "delay": max(0.0, t0 - p["a"]), "ea": lo - p["a"], "eb": hi - p["a"]})
                elif o["a"] - half <= p["t"] < o["b"]:
                    i = min(max(0, int(round((p["t"] - t0) * fps_o))), max(0, n - 1))
                    fp = os.path.join(d, f"{i:05d}.png")
                    if os.path.isfile(fp):
                        p["ovs"].append({"file": fp})
                continue
            if not o.get("png"):
                continue
            if p["kind"] == "clip":
                lo, hi = max(o["a"], p["a"]), min(o["b"], p["b"])
                if hi - lo > 0.01:
                    p["ovs"].append({"file": asset_file(o["png"]), "ea": lo - p["a"], "eb": hi - p["a"]})
            else:
                if o["a"] - half <= p["t"] < o["b"]:
                    p["ovs"].append({"file": asset_file(o["png"])})
        if p["kind"] == "freeze" and p.get("png"):
            p["ovs"].append({"file": asset_file(p["png"])})
    return pieces


def build_export_cmd(info, pieces, height, codec, quality, out_path, encoder, srcs=None):
    """srcs: [{"info", "off"}] = le clip del progetto in fila (una sola per un video singolo)."""
    srcs = srcs or [{"info": info, "off": 0.0}]
    ow, oh = out_dims(info, height)
    hw = encoder.endswith("_qsv")
    pixfmt = "nv12" if hw else "yuv420p"
    F = info["fps_str"]
    fpsv = info["fps"]
    K = len(srcs)

    def src_of(t):
        k = 0
        for i, sr in enumerate(srcs):
            if t >= sr["off"] - 1e-6:
                k = i
        return k
    for p in pieces:
        p["src"] = src_of(p["a"] if p["kind"] == "clip" else p["t"])
    # per ogni clip leggo solo il tratto che serve
    win = {}
    for p in pieces:
        off = srcs[p["src"]]["off"]
        a = (p["a"] if p["kind"] == "clip" else p["t"]) - off
        b = (p["b"] if p["kind"] == "clip" else p["t"] + 1.0) - off
        lo, hi = win.get(p["src"], (a, b))
        win[p["src"]] = (min(lo, a), max(hi, b))
    used = sorted(win)
    in_idx = {k: i for i, k in enumerate(used)}

    # input degli effetti: immagini fisse (una volta sola) e sequenze di fotogrammi (una per uso)
    NI = len(used)
    inputs, png_idx = [], {}
    for p in pieces:
        for ov in p["ovs"]:
            if ov.get("file"):
                if ov["file"] not in png_idx:
                    inputs.append(["-i", ov["file"]])
                    png_idx[ov["file"]] = NI + len(inputs) - 1
            else:
                inputs.append(["-framerate", f"{ov['fps']:.6f}", "-start_number", "0", "-i", os.path.join(ov["seq"], "%05d.png")])
                ov["idx"] = NI + len(inputs) - 1

    parts, pads = [], []
    audio = any(sr["info"].get("has_audio") for sr in srcs)
    total = 0.0
    for i, p in enumerate(pieces):
        sr = srcs[p["src"]]
        sinfo, iv = sr["info"], in_idx[p["src"]]
        t0 = win[p["src"]][0] + sr["off"]           # inizio letto di quella clip (tempo del progetto)
        sw, sh = sinfo["width"], sinfo["height"]
        pre = pre_filters(sinfo)
        if p["kind"] == "clip":
            a, b = p["a"] - t0, p["b"] - t0
            chain = f"[{iv}:v]trim=start={a:.5f}:end={b:.5f},setpts=PTS-STARTPTS{pre}"
            plen = b - a
        else:
            a = p["t"] - t0
            plen = 1.0 / fpsv + p["d"]
            chain = (f"[{iv}:v]trim=start={a:.5f}:end={a + 0.5:.5f},setpts=PTS-STARTPTS{pre},fps={F},"
                     f"trim=end_frame=1,tpad=stop_mode=clone:stop_duration={p['d']:.4f}")
        z = min(max(p["z"], 1.0), 8.0)
        if z > 1.001:
            cw, ch = sw / z, sh / z
            cx = min(max(p["cx"], 0.5 / z), 1 - 0.5 / z)
            cy = min(max(p["cy"], 0.5 / z), 1 - 0.5 / z)
            x, y = cx * sw - cw / 2, cy * sh - ch / 2
            chain += f",scale={sw}:{sh},crop={int(cw) // 2 * 2}:{int(ch) // 2 * 2}:{max(0, int(x))}:{max(0, int(y))}"
        if K > 1:   # clip di formato diverso: stessa misura finale, con bande se serve
            chain += f",scale={ow}:{oh}:force_original_aspect_ratio=decrease:flags=lanczos,pad={ow}:{oh}:(ow-iw)/2:(oh-ih)/2,setsar=1,fps={F}"
        else:
            chain += f",scale={ow}:{oh}:flags=lanczos,setsar=1,fps={F}"
        last = f"p{i}"
        parts.append(chain + f"[{last}]")
        for j, ov in enumerate(p["ovs"]):
            ea, eb = ov.get("ea"), ov.get("eb")
            if ov.get("file"):
                k = png_idx[ov["file"]]
                parts.append(f"[{k}:v]scale={ow}:{oh},format=rgba[o{i}_{j}]")
                extra = ""
            else:   # effetto che segue i giocatori: fotogrammi allineati al tempo del pezzo
                k = ov["idx"]
                tr = f"trim=start={ov['skip']:.5f}," if ov["skip"] > 0 else ""
                parts.append(f"[{k}:v]{tr}setpts=PTS-STARTPTS+{ov['delay']:.5f}/TB,scale={ow}:{oh},format=rgba[o{i}_{j}]")
                extra = ":eof_action=pass"
            en = f":enable='between(t,{ea:.4f},{eb:.4f})'" if ea is not None else ""
            nxt = f"p{i}_{j}"
            parts.append(f"[{last}][o{i}_{j}]overlay=0:0:format=auto{extra}{en}[{nxt}]")
            last = nxt
        parts.append(f"[{last}]format={pixfmt}[v{i}]")
        pads.append(f"[v{i}]")
        if audio:
            if p["kind"] == "clip" and sinfo.get("has_audio"):
                parts.append(f"[{iv}:a:0]atrim=start={a:.5f}:end={b:.5f},asetpts=PTS-STARTPTS,"
                             f"aresample=48000:async=1,aformat=sample_rates=48000:channel_layouts=stereo[a{i}]")
            else:
                parts.append(f"aevalsrc=0|0:c=stereo:s=48000:d={plen:.5f},"
                             f"aformat=sample_fmts=fltp:sample_rates=48000:channel_layouts=stereo[a{i}]")
            pads.append(f"[a{i}]")
        total += plen
    n = len(pieces)
    parts.append("".join(pads) + f"concat=n={n}:v=1:a={1 if audio else 0}[vout]" + ("[aout]" if audio else ""))
    graph = ";".join(parts)

    br = video_bitrate(ow, oh, fpsv, codec, quality)
    cmd = [FFMPEG, "-hide_banner", "-y", "-nostats", "-progress", "pipe:1"]
    if HWACCEL:
        cmd += ["-hwaccel", "auto"]
    for k in used:
        lo, hi = win[k]
        lo = max(0.0, lo)
        if HWACCEL and k != used[0]:
            cmd += ["-hwaccel", "auto"]
        cmd += ["-ss", f"{lo:.5f}", "-t", f"{(hi - lo) + 1.0:.5f}", "-i", srcs[k]["info"]["path"]]
    for a_ in inputs:
        cmd += a_
    gpath = None
    if len(graph) < 20000:
        cmd += ["-filter_complex", graph, "-map", "[vout]"]
    else:  # grafo molto lungo: lo passiamo da file (sintassi FFmpeg 7+)
        gpath = out_path + ".filtri.txt"
        with open(gpath, "w", encoding="utf-8") as f:
            f.write(graph)
        cmd += ["-/filter_complex", gpath, "-map", "[vout]"]
    if audio:
        cmd += ["-map", "[aout]", "-c:a", "aac", "-b:a", "160k"]
    cmd += enc_args(encoder, br)
    cmd += ["-movflags", "+faststart", out_path]
    return cmd, total, gpath


def worker(qname):
    while True:
        EVENTS[qname].wait()
        with JOB_LOCK:
            jid = QUEUES[qname].pop(0) if QUEUES[qname] else None
            if not QUEUES[qname]:
                EVENTS[qname].clear()
        if not jid:
            continue
        job = JOBS[jid]
        if job["cancel"]:
            job["status"] = "annullato"
            continue
        job["status"] = "in corso"
        try:
            if job["kind"] == "export":
                do_export(job)
            else:
                do_prepare(job)
        except Exception as e:
            log("job error", traceback.format_exc())
            job["status"] = "errore"
            job["error"] = str(e)
        if job["kind"] == "export":
            clean_temp_assets()


def do_export(job):
    p = job["payload"]
    clips = p.get("clips") or [{"path": p["path"], "off": 0.0}]
    srcs = [{"info": probe(c["path"]), "off": float(c.get("off") or 0)} for c in clips]
    info = srcs[0]["info"]
    codec = p.get("codec", "h264")
    enc = CAPS.get(codec) or CAPS["h264"]
    out = unique_path(p["out"])
    job["out"] = out
    pieces = build_pieces(info, p["segs"], p.get("freezes"), p.get("overlays"), [s["off"] for s in srcs[1:]])
    if not pieces:
        raise RuntimeError("Nessun tratto da esportare")
    encoders = [enc] + ([sw_fallback(enc)] if sw_fallback(enc) else [])
    rc, err, gpath = 1, "", None
    for e in encoders:
        job["encoder"] = e
        job["progress"] = 0.0
        cmd, total, gpath = build_export_cmd(info, pieces, p.get("height"), codec, p.get("quality", "normale"), out, e, srcs)
        rc, err = run_ffmpeg_job(job, cmd, total)
        if rc == 0 or job["cancel"]:
            break
        log("encoder failed", e, err)
    try:
        if gpath:
            os.remove(gpath)
    except Exception:
        pass
    if job["cancel"]:
        job["status"] = "annullato"
        try:
            os.remove(out)
        except Exception:
            pass
    elif rc == 0:
        job["status"] = "completato"
        job["progress"] = 1.0
    else:
        job["status"] = "errore"
        job["error"] = err[-700:] or "Errore sconosciuto"


def do_prepare(job):
    p = job["payload"]
    info = probe(p["path"])
    out, mode = p["out"], p["mode"]
    tmp = out + ".part.mp4"
    cmd = [FFMPEG, "-hide_banner", "-y", "-nostats", "-progress", "pipe:1"]
    if mode == "remux":
        cmd += ["-fflags", "+genpts", "-i", p["path"], "-map", "0:v:0", "-map", "0:a:0?", "-c:v", "copy"]
        if info["vcodec"] == "hevc":
            cmd += ["-tag:v", "hvc1"]
        if info["has_audio"] and info["acodec"] in ("aac", "mp3"):
            cmd += ["-c:a", "copy"]
        else:
            cmd += ["-c:a", "aac", "-b:a", "192k", "-ac", "2"]
        cmd += ["-avoid_negative_ts", "make_zero", "-movflags", "+faststart", tmp]
        job["encoder"] = "copia"
        rc, err = run_ffmpeg_job(job, cmd, info["duration"])
        if rc != 0 and not job["cancel"]:
            log("remux failed, transcoding", err)
            mode = "transcode"
            cmd = [FFMPEG, "-hide_banner", "-y", "-nostats", "-progress", "pipe:1"]
    if mode == "transcode":
        enc = CAPS["h264"]
        h = min(info["height"], 1080)
        h -= h % 2
        w = int(round(h * info["width"] / info["height"] / 2.0)) * 2
        br = video_bitrate(w, h, info["fps"], "h264", "alta")
        pf = "nv12" if enc.endswith("_qsv") else "yuv420p"
        vf = pre_filters(info).lstrip(",")
        vf = (vf + "," if vf else "") + f"scale={w}:{h}:flags=bicubic,setsar=1,format={pf}"
        if HWACCEL:
            cmd += ["-hwaccel", "auto"]
        gop = max(6, int(round(info["fps"] / 2)))
        cmd += ["-i", p["path"], "-map", "0:v:0", "-map", "0:a:0?", "-vf", vf]
        cmd += enc_args(enc, br) + ["-g", str(gop), "-c:a", "aac", "-b:a", "192k", "-ac", "2",
                                     "-movflags", "+faststart", tmp]
        job["encoder"] = enc
        rc, err = run_ffmpeg_job(job, cmd, info["duration"])
        if rc != 0 and enc.endswith("_qsv") and not job["cancel"]:
            sw = sw_fallback(enc)
            if sw:
                cmd = [c for c in cmd if c not in ("-hwaccel", "auto")]
                i = cmd.index("-c:v")
                cmd = cmd[:i] + enc_args(sw, br) + cmd[i + len(enc_args(enc, br)):]
                cmd = [c.replace("format=nv12", "format=yuv420p") for c in cmd]
                job["encoder"] = sw
                rc, err = run_ffmpeg_job(job, cmd, info["duration"])
    if rc == 0 and not job["cancel"]:
        os.replace(tmp, out)
        job["status"] = "completato"
        job["progress"] = 1.0
    else:
        try:
            os.remove(tmp)
        except Exception:
            pass
        job["status"] = "annullato" if job["cancel"] else "errore"
        job["error"] = None if job["cancel"] else (err[-600:] or "Conversione non riuscita")


# ----------------------------------------------------------------------------
# Miniature
# ----------------------------------------------------------------------------
THUMB_N = 80
THUMB_BUSY = set()
THUMB_LOCK = threading.Lock()


def thumb_path(path):
    return os.path.join(CACHE_DIR, "thumbs_" + file_key(path) + ".jpg")


def make_thumbs(path, duration):
    out = thumb_path(path)
    tmp = out + ".part.jpg"
    try:
        info = probe(path)
        n = THUMB_N
        rate = n / max(duration, 0.1)
        pre = ",bwdif" if info.get("interlaced") else ""
        for skip in ((True, False) if duration > 300 else (False,)):
            cmd = [FFMPEG, "-hide_banner", "-loglevel", "error", "-y"]
            if skip:
                cmd += ["-skip_frame", "nokey"]
            if HWACCEL:
                cmd += ["-hwaccel", "auto"]
            cmd += ["-i", path, "-an", "-sn", "-vf",
                    f"fps={rate:.6f}{pre},scale=-2:90:flags=fast_bilinear,setsar=1,tile={n}x1",
                    "-frames:v", "1", "-q:v", "5", "-update", "1", tmp]
            r = run(cmd, 1800)
            if r.returncode == 0 and os.path.exists(tmp):
                os.replace(tmp, out)
                return
            log("thumb fail", skip, r.stderr[-400:])
    except Exception as e:
        log("thumb error", e)
    finally:
        with THUMB_LOCK:
            THUMB_BUSY.discard(path)


# ----------------------------------------------------------------------------
# Finestre di dialogo native
# ----------------------------------------------------------------------------
DIALOG_LOCK = threading.Lock()
VIDEO_FILTER = ";".join("*" + e for e in sorted(VIDEO_EXT))
IMAGE_FILTER = ";".join("*" + e for e in sorted(IMAGE_EXT_BROWSER | IMAGE_EXT_CONVERT))


def _tk_dialog(kind, initial=None):
    import tkinter
    from tkinter import filedialog
    root = tkinter.Tk()
    root.withdraw()
    try:
        root.attributes("-topmost", True)
        root.update()
        if kind in ("files", "image"):
            flt = VIDEO_FILTER if kind == "files" else IMAGE_FILTER
            label = "Video" if kind == "files" else "Immagini"
            res = filedialog.askopenfilenames(parent=root, title="Apri video" if kind == "files" else "Inserisci immagine",
                                              initialdir=initial or None,
                                              filetypes=[(label, flt.replace(";", " ")), ("Tutti i file", "*.*")])
            return [os.path.normpath(p) for p in (root.tk.splitlist(res) if res else [])]
        res = filedialog.askdirectory(parent=root, title="Scegli cartella", initialdir=initial or None)
        return [os.path.normpath(res)] if res else []
    finally:
        root.destroy()


def _ps_dialog(kind, initial=None):
    ini = (initial or "").replace("'", "''")
    if kind in ("files", "image"):
        flt = VIDEO_FILTER if kind == "files" else IMAGE_FILTER
        label = "Video" if kind == "files" else "Immagini"
        script = ("Add-Type -AssemblyName System.Windows.Forms;"
                  "$d=New-Object System.Windows.Forms.OpenFileDialog;$d.Multiselect=$true;"
                  f"$d.Filter='{label}|{flt}|Tutti i file|*.*';$d.InitialDirectory='{ini}';"
                  "$f=New-Object System.Windows.Forms.Form;$f.TopMost=$true;"
                  "if($d.ShowDialog($f) -eq 'OK'){[Console]::OutputEncoding=[Text.Encoding]::UTF8;$d.FileNames -join \"`n\"}")
    else:
        script = ("Add-Type -AssemblyName System.Windows.Forms;"
                  "$d=New-Object System.Windows.Forms.FolderBrowserDialog;"
                  f"$d.SelectedPath='{ini}';$f=New-Object System.Windows.Forms.Form;$f.TopMost=$true;"
                  "if($d.ShowDialog($f) -eq 'OK'){[Console]::OutputEncoding=[Text.Encoding]::UTF8;$d.SelectedPath}")
    r = run(["powershell", "-NoProfile", "-STA", "-Command", script], 3600)
    return [l.strip() for l in r.stdout.splitlines() if l.strip()]


def _osa_dialog(kind, initial=None):
    def q(x):
        return '"' + x.replace("\\", "\\\\").replace('"', '\\"') + '"'
    loc = f" default location (POSIX file {q(initial)})" if initial and os.path.isdir(initial) else ""
    if kind in ("files", "image"):
        types = '{"public.movie", "public.video", "public.mpeg-4", "com.apple.quicktime-movie", "public.avi", "org.matroska.mkv", "public.mpeg-2-transport-stream"}' \
            if kind == "files" else '{"public.image"}'
        prompt = "Apri video" if kind == "files" else "Inserisci immagine"
        script = (f'set fs to choose file with prompt {q(prompt)} of type {types}{loc} with multiple selections allowed\n'
                  'set out to ""\nrepeat with f in fs\nset out to out & POSIX path of f & linefeed\nend repeat\nreturn out')
    else:
        script = f'return POSIX path of (choose folder with prompt "Scegli cartella"{loc})'
    r = run(["osascript", "-e", 'tell application "System Events" to activate', "-e", script], 3600)
    if r.returncode != 0:
        return []
    return [l.strip().rstrip("/") if kind not in ("files", "image") else l.strip() for l in r.stdout.splitlines() if l.strip()]


def pick(kind, initial=None):
    if IS_MAC:
        with DIALOG_LOCK:
            return _osa_dialog(kind, initial)
    with DIALOG_LOCK:
        try:
            return _tk_dialog(kind, initial)
        except Exception as e:
            log("tk dialog failed", e)
            if IS_WIN:
                return _ps_dialog(kind, initial)
            raise


def import_image(path):
    ext = os.path.splitext(path)[1].lower()
    aid = secrets.token_urlsafe(9).replace("-", "a").replace("_", "b")
    if ext in IMAGE_EXT_BROWSER:
        if ext == ".jfif":
            ext = ".jpg"
        dst = os.path.join(ASSET_DIR, aid + ext)
        shutil.copyfile(path, dst)
        return aid + ext
    if not FFMPEG:
        raise RuntimeError("Formato immagine non supportato senza FFmpeg")
    dst = os.path.join(ASSET_DIR, aid + ".png")
    r = run([FFMPEG, "-hide_banner", "-loglevel", "error", "-y", "-i", path, "-frames:v", "1", dst], 60)
    if r.returncode != 0:
        raise RuntimeError("Impossibile leggere l'immagine: " + r.stderr[-200:])
    return aid + ".png"


# ----------------------------------------------------------------------------
# AI: riconoscimento giocatori (processo separato con OpenVINO: NPU / GPU / CPU)
# ----------------------------------------------------------------------------
AI_DIR = os.path.join(RES_DIR, "ai") if (IS_MAC and FROZEN) else os.path.join(APP_DIR, "ai")
AI = {"state": "off", "device": None, "error": None, "proc": None, "last": 0.0}
AI_IDLE_STOP = 600          # risparmio batteria: dopo 10 minuti senza uso l'AI si spegne (si riaccende da sola)
AI_LOCK = threading.Lock()


def ai_python():
    if not FROZEN:
        return sys.executable
    if IS_MAC:
        return sys.executable
    try:
        with open(os.path.join(AI_DIR, "python.txt"), encoding="utf-8-sig") as f:
            p = f.read().strip()
        return p if os.path.isfile(p) else None
    except OSError:
        return None


def ai_start():
    with AI_LOCK:
        if AI["state"] in ("loading", "ready"):
            return
        py = ai_python()
        worker = os.path.join(AI_DIR, "ai_worker.py")
        if not py or not os.path.isfile(worker) or not os.path.isfile(os.path.join(AI_DIR, "yolov8s-seg.onnx")):
            AI.update(state="error", error="Componente AI non installato" + ("" if IS_MAC else " (riesegui installa.bat)"))
            return
        AI.update(state="loading", error=None)
    try:
        cmd = [py, "--ai-worker", os.path.join(DATA_DIR, "ai_cache")] if (IS_MAC and FROZEN) else [py, "-u", worker, os.path.join(DATA_DIR, "ai_cache")]
        proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, env={**os.environ, "TAGLIO_AI_DIR": AI_DIR, "TAGLIO_PY_DIRECT": "1"},
                                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, encoding="utf-8",
                                creationflags=NO_WINDOW)
        first = json.loads(proc.stdout.readline() or "{}")
        if not first.get("ready"):
            AI.update(state="error", error=first.get("error") or "AI non avviata")
            log("AI error", AI["error"])
            return
        AI.update(state="ready", device=first.get("device"), proc=proc, last=time.time())
        log("AI pronta su", first.get("device"), first.get("notes"))
    except Exception as e:
        AI.update(state="error", error=str(e))
        log("AI start error", e)


def ai_ensure():
    """Accende l'AI solo quando serve (e aspetta che sia pronta)."""
    AI["last"] = time.time()
    if AI["state"] in ("off",) or (AI["state"] == "error" and AI.get("proc") is None and AI.get("error") == "spenta"):
        ai_start()
    t0 = time.time()
    while AI["state"] == "loading" and time.time() - t0 < 180:
        time.sleep(0.2)
    if AI["state"] != "ready":
        raise RuntimeError(AI.get("error") or "AI non pronta")
    AI["last"] = time.time()


def ai_idle_watch():
    while True:
        time.sleep(30)
        if AI["state"] == "ready" and time.time() - AI["last"] > AI_IDLE_STOP and not AI_LOCK.locked():
            with AI_LOCK:
                pr = AI.get("proc")
                AI.update(state="off", proc=None)
            try:
                pr.terminate()
            except Exception:
                pass
            log("AI spenta per inattivita' (risparmio batteria)")


def ai_segment(jpeg_bytes):
    ai_ensure()
    rid = secrets.token_hex(5)
    src = os.path.join(CACHE_DIR, f"aiframe_{rid}.jpg")
    out = os.path.join(CACHE_DIR, f"aimask_{rid}.png")
    with open(src, "wb") as f:
        f.write(jpeg_bytes)
    try:
        with AI_LOCK:
            pr = AI["proc"]
            pr.stdin.write(json.dumps({"id": rid, "src": src, "out": out}) + "\n")
            pr.stdin.flush()
            line = pr.stdout.readline()
        if not line:
            AI.update(state="error", error="Il processo AI si e' chiuso", proc=None)
            raise RuntimeError(AI["error"])
        r = json.loads(line)
        if not r.get("ok"):
            raise RuntimeError(r.get("error") or "errore AI")
        with open(out, "rb") as f:
            r["mask"] = "data:image/png;base64," + base64.b64encode(f.read()).decode("ascii")
        return r
    finally:
        for fp in (src, out):
            try:
                os.remove(fp)
            except OSError:
                pass


def ai_analyze(jpeg_bytes):
    ai_ensure()
    rid = secrets.token_hex(5)
    src = os.path.join(CACHE_DIR, f"aiframe_{rid}.jpg")
    with open(src, "wb") as f:
        f.write(jpeg_bytes)
    try:
        with AI_LOCK:
            pr = AI["proc"]
            pr.stdin.write(json.dumps({"id": rid, "cmd": "analyze", "src": src}) + "\n")
            pr.stdin.flush()
            line = pr.stdout.readline()
        if not line:
            AI.update(state="error", error="Il processo AI si e' chiuso", proc=None)
            raise RuntimeError(AI["error"])
        r = json.loads(line)
        if not r.get("ok"):
            raise RuntimeError(r.get("error") or "errore AI")
        res = r["result"]
        res["ms"] = r.get("ms")
        return res
    finally:
        try:
            os.remove(src)
        except OSError:
            pass


def ai_cmd(payload):
    """Manda un comando al processo AI e aspetta la risposta (anche lunga: tracciamento, gesto)."""
    ai_ensure()
    payload.setdefault("id", secrets.token_hex(5))
    with AI_LOCK:
        pr = AI["proc"]
        pr.stdin.write(json.dumps(payload) + "\n")
        pr.stdin.flush()
        line = pr.stdout.readline()
    AI["last"] = time.time()
    if not line:
        AI.update(state="error", error="Il processo AI si e' chiuso", proc=None)
        raise RuntimeError(AI["error"])
    r = json.loads(line)
    if not r.get("ok"):
        raise RuntimeError(r.get("error") or "errore AI")
    return r


def extract_frames(path, t, dur, max_w=1280, step=1, max_n=480):
    """Fotogrammi da t a t+dur (uno ogni 'step') in una cartella temporanea. Ritorna (cartella, file, fps effettivi)."""
    info = probe(path)
    fps = float(info.get("fps") or 25)
    d = os.path.join(CACHE_DIR, "aitrk_" + secrets.token_hex(5))
    os.makedirs(d, exist_ok=True)
    vf = f"scale='min({max_w},iw)':-2"
    if step > 1:
        vf = f"fps={fps / step:.6f}," + vf
    cmd = [FFMPEG, "-hide_banner", "-loglevel", "error", "-y", "-ss", f"{max(0.0, t):.4f}", "-i", path,
           "-t", f"{dur:.4f}", "-vf", vf, "-fps_mode", "passthrough", "-frames:v", str(max_n), "-q:v", "3",
           os.path.join(d, "%05d.jpg")]
    r = run(cmd, 600)
    files = sorted(os.path.join(d, f) for f in os.listdir(d) if f.endswith(".jpg"))
    if r.returncode != 0 or not files:
        shutil.rmtree(d, ignore_errors=True)
        raise RuntimeError("Non riesco a leggere i fotogrammi: " + (r.stderr or "")[-200:])
    return d, files, fps / step, info


def ai_track(b):
    """Segue uno o più giocatori per qualche secondo (rilevamento fotogramma per fotogramma)."""
    pts = (b.get("points") or [])[:8]
    if not pts:
        raise RuntimeError("Nessun giocatore scelto")
    dur = min(max(float(b.get("dur") or 3), 0.2), 20)
    fps0 = float(probe(b["path"]).get("fps") or 25)
    step = max(1, int(round(fps0 / 30)))          # oltre i 30 fps basta un fotogramma ogni 2
    d, files, fps, info = extract_frames(b["path"], float(b["t"]), dur, 1280, step, 600)
    try:
        r = ai_cmd({"cmd": "track", "frames": files, "points": pts})
        return {"fps": fps, "t0": float(b["t"]), "n": len(files), "tracks": r["tracks"], "lost": r.get("lost"), "ms": r.get("ms")}
    finally:
        shutil.rmtree(d, ignore_errors=True)


def ai_gesture(b):
    """Analisi del gesto: postura (26 punti del corpo) e palla, fotogramma per fotogramma."""
    t0, t1 = float(b["t0"]), float(b["t1"])
    if t1 - t0 < 0.05:
        raise RuntimeError("Tratto troppo corto")
    d, files, fps, info = extract_frames(b["path"], t0, min(t1 - t0, 6.0), 1280, 1, 480)
    try:
        idx = int(round((float(b.get("tc", t0)) - t0) * fps))
        r = ai_cmd({"cmd": "gesture", "frames": files, "point": b["point"], "ball": bool(b.get("ball", True)), "idx": idx})
        return {"fps": fps, "t0": t0, "n": len(files), "frames": r["frames"], "w": r.get("w"), "h": r.get("h"),
                "device": r.get("device"), "ms": r.get("ms"), "src_w": info["width"], "src_h": info["height"]}
    finally:
        shutil.rmtree(d, ignore_errors=True)


def save_clip(b):
    """Visualizzatore: salva il tratto da A a B come video nella cartella Download (usa la scheda video)."""
    path, a, bb = b["path"], float(b["a"]), float(b["b"])
    if bb - a < 0.1:
        raise RuntimeError("Il tratto è troppo corto")
    info = probe(path)
    base = re.sub(r"[^\w .-]", "", os.path.splitext(os.path.basename(path))[0], flags=re.U).strip() or "Taglio"
    mmss = lambda x: f"{int(x // 60):02d}-{int(x % 60):02d}"
    out = unique_path(os.path.join(downloads_dir(), f"{base[:90]} clip {mmss(a)} {mmss(bb)}.mp4"))
    w, h = info["width"], info["height"]
    br = video_bitrate(w, h, info["fps"], "h264", "alta")
    enc = CAPS.get("h264") or "libx264"
    pre = pre_filters(info).lstrip(",")
    for e in [enc] + ([sw_fallback(enc)] if sw_fallback(enc) else []):
        cmd = [FFMPEG, "-hide_banner", "-loglevel", "error", "-y"]
        if HWACCEL:
            cmd += ["-hwaccel", "auto"]
        cmd += ["-ss", f"{a:.4f}", "-i", path, "-t", f"{bb - a:.4f}", "-map", "0:v:0", "-map", "0:a:0?"]
        vf = ",".join(x for x in (pre, "scale=trunc(iw/2)*2:trunc(ih/2)*2", "format=nv12" if e.endswith("_qsv") else "format=yuv420p") if x)
        cmd += ["-vf", vf] + enc_args(e, br) + ["-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart", out]
        r = run(cmd, 3600)
        if r.returncode == 0 and os.path.isfile(out) and os.path.getsize(out) > 1000:
            return {"path": out}
        log("clip failed", e, (r.stderr or "")[-300:])
    try:
        os.remove(out)
    except OSError:
        pass
    raise RuntimeError("Salvataggio della clip non riuscito")


def downloads_dir():
    if IS_WIN:
        try:
            import winreg
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                                r"Software\Microsoft\Windows\CurrentVersion\Explorer\User Shell Folders") as k:
                v, _ = winreg.QueryValueEx(k, "{374DE290-123F-4565-9164-39C4925E467B}")
                d = os.path.expandvars(v)
                if os.path.isdir(d):
                    return d
        except Exception:
            pass
    d = os.path.join(os.path.expanduser("~"), "Downloads")
    os.makedirs(d, exist_ok=True)
    return d


# ----------------------------------------------------------------------------
# Pulizia: niente file inutili lasciati in giro
# ----------------------------------------------------------------------------
def touch(fp):
    try:
        os.utime(fp, None)
    except OSError:
        pass


def dir_size(d):
    tot = 0
    for fn in os.listdir(d):
        try:
            tot += os.path.getsize(os.path.join(d, fn))
        except OSError:
            pass
    return tot


def project_is_empty(d):
    segs = d.get("segs") or []
    return (len(segs) <= 1 and not any(x.get("del") or (x.get("z") or 1) > 1 for x in segs)
            and not d.get("freezes") and not d.get("overlays"))


def load_projects():
    keymap = {}
    for pth in STATE.get("recent", []):
        keymap[file_key(pth)] = pth
    out = []
    for fn in os.listdir(PROJ_DIR):
        if not fn.endswith(".json"):
            continue
        fp = os.path.join(PROJ_DIR, fn)
        try:
            with open(fp, encoding="utf-8") as f:
                d = json.load(f)
        except Exception:
            continue
        key = fn[:-5]
        out.append((key, fp, d, d.get("path") or keymap.get(key)))
    return out


def cache_files_for(key):
    return [os.path.join(CACHE_DIR, fn) for fn in os.listdir(CACHE_DIR) if key in fn]


def referenced_assets(include_tmp=True):
    ids = set()
    for _, _, d, _ in load_projects():
        for grp in (d.get("freezes") or []) + (d.get("overlays") or []):
            for sh in grp.get("shapes") or []:
                if sh.get("t") in ("img", "clone") and isinstance(sh.get("id"), str) and not sh["id"].startswith("data:"):
                    ids.add(sh["id"])
    if include_tmp:
        with JOB_LOCK:
            for j in JOBS.values():
                if j["kind"] == "export" and j["status"] in ("in coda", "in corso"):
                    for g in (j["payload"].get("freezes") or []) + (j["payload"].get("overlays") or []):
                        if g.get("png"):
                            ids.add(g["png"])
                        if g.get("seq"):
                            ids.add(g["seq"])
    return ids


def gc_assets(min_age=3600):
    """Cancella le immagini non usate da nessun progetto (e i disegni temporanei delle esportazioni)."""
    try:
        refs = referenced_assets()
        now = time.time()
        for fn in os.listdir(ASSET_DIR):
            fp = os.path.join(ASSET_DIR, fn)
            if fn in refs:
                continue
            if now - os.path.getmtime(fp) > min_age:
                if os.path.isdir(fp):
                    shutil.rmtree(fp, ignore_errors=True)
                else:
                    os.remove(fp)
    except Exception as e:
        log("gc error", e)


def clean_temp_assets():
    try:
        refs = referenced_assets()
        for fn in os.listdir(ASSET_DIR):
            if fn.startswith("tmp") and fn not in refs:
                fp = os.path.join(ASSET_DIR, fn)
                if os.path.isdir(fp):
                    shutil.rmtree(fp, ignore_errors=True)
                else:
                    os.remove(fp)
    except Exception as e:
        log("tmp clean error", e)


def housekeeping():
    time.sleep(8)
    try:
        now = time.time()
        for fn in os.listdir(CACHE_DIR):
            fp = os.path.join(CACHE_DIR, fn)
            busy = jobs_running("prep")
            if (".part" in fn and not busy) or (fn.startswith("ai") and now - os.path.getmtime(fp) > 60) or now - os.path.getmtime(fp) > 21 * 86400:
                try:
                    os.remove(fp)
                except OSError:
                    pass
        for key, fp, d, _ in load_projects():
            if project_is_empty(d) and not d.get("clips"):
                os.remove(fp)
        for fn in os.listdir(PROJ_DIR):
            if fn.endswith(".tmp"):
                os.remove(os.path.join(PROJ_DIR, fn))
        gc_assets(3600)
        if os.path.exists(LOG_PATH) and os.path.getsize(LOG_PATH) > 1_000_000:
            with open(LOG_PATH, "rb") as f:
                f.seek(-200_000, 2)
                tail = f.read()
            with open(LOG_PATH, "wb") as f:
                f.write(tail)
        stale = os.path.join(DATA_DIR, "stato.json.tmp")
        if os.path.exists(stale):
            os.remove(stale)
    except Exception as e:
        log("housekeeping error", e)


# ----------------------------------------------------------------------------
# Stato persistente
# ----------------------------------------------------------------------------
STATE_PATH = os.path.join(DATA_DIR, "stato.json")
STATE_LOCK = threading.Lock()


def load_state():
    try:
        with open(STATE_PATH, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {"recent": [], "outdir": None, "settings": {}}


def save_state(st):
    with STATE_LOCK:
        tmp = STATE_PATH + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(st, f, ensure_ascii=False, indent=1)
        os.replace(tmp, STATE_PATH)


STATE = load_state()


def add_recent(paths):
    rec = [p for p in STATE.get("recent", []) if p not in paths]
    STATE["recent"] = (list(paths) + rec)[:60]
    save_state(STATE)


# ----------------------------------------------------------------------------
# Server HTTP
# ----------------------------------------------------------------------------
LAST_PING = [time.time()]
BYE_AT = [0.0]
WINDOWS = {}  # finestre aperte: id -> ultimo segnale
SERVER_INFO = os.path.join(DATA_DIR, "server.json")
SERVER_URL = [""]
MIME = {".mp4": "video/mp4", ".m4v": "video/mp4", ".mov": "video/mp4", ".qt": "video/mp4", ".webm": "video/webm",
        ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png", ".webp": "image/webp", ".gif": "image/gif",
        ".bmp": "image/bmp", ".avif": "image/avif", ".svg": "image/svg+xml", ".ico": "image/x-icon",
        ".html": "text/html; charset=utf-8", ".js": "text/javascript; charset=utf-8", ".css": "text/css; charset=utf-8"}


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "Taglio"

    def log_message(self, fmt, *args):
        pass

    def send_json(self, obj, code=200):
        data = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def body(self):
        n = int(self.headers.get("Content-Length") or 0)
        if not n:
            return {}
        raw = self.rfile.read(n).decode("utf-8")
        return json.loads(raw) if raw.strip() else {}

    def authed(self, q):
        return (q.get("t", [""])[0] == TOKEN) or (self.headers.get("X-Token") == TOKEN)

    def send_file(self, path, mime=None, cache="no-cache"):
        try:
            size = os.path.getsize(path)
        except OSError:
            self.send_error(404)
            return
        mime = mime or MIME.get(os.path.splitext(path)[1].lower(), "video/mp4")
        rng = self.headers.get("Range")
        start, end = 0, size - 1
        code = 200
        if rng:
            m = re.match(r"bytes=(\d*)-(\d*)", rng)
            if m:
                if m.group(1):
                    start = int(m.group(1))
                    if m.group(2):
                        end = min(int(m.group(2)), size - 1)
                elif m.group(2):
                    start = max(0, size - int(m.group(2)))
                if start >= size:
                    self.send_response(416)
                    self.send_header("Content-Range", f"bytes */{size}")
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                code = 206
        length = end - start + 1
        self.send_response(code)
        self.send_header("Content-Type", mime)
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Content-Length", str(length))
        self.send_header("Cache-Control", cache)
        if code == 206:
            self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
        self.end_headers()
        if self.command == "HEAD":
            return
        try:
            with open(path, "rb") as f:
                f.seek(start)
                left = length
                while left > 0:
                    chunk = f.read(min(1 << 20, left))
                    if not chunk:
                        break
                    self.wfile.write(chunk)
                    left -= len(chunk)
        except (ConnectionResetError, BrokenPipeError, ConnectionAbortedError):
            pass

    def do_HEAD(self):
        self.do_GET()

    def do_GET(self):
        u = urllib.parse.urlparse(self.path)
        q = urllib.parse.parse_qs(u.query)
        try:
            page = {"/": "editor.html", "/editor": "editor.html", "/viewer": "viewer.html"}.get(u.path)
            if page:
                self.send_file(os.path.join(WEB_DIR, page), "text/html; charset=utf-8", "no-store")
                return
            if u.path.startswith("/static/"):
                name = os.path.basename(u.path)
                fp = os.path.join(WEB_DIR, name)
                if os.path.isfile(fp):
                    self.send_file(fp, cache="no-store")
                else:
                    self.send_error(404)
                return
            if not self.authed(q):
                self.send_error(403)
                return
            p = q.get("p", [""])[0]
            if u.path == "/media":
                ext = os.path.splitext(p)[1].lower()
                inside_cache = os.path.abspath(p).startswith(os.path.abspath(CACHE_DIR))
                if ext not in VIDEO_EXT and not inside_cache:
                    self.send_error(403)
                    return
                self.send_file(p)
            elif u.path == "/thumbs":
                tp = thumb_path(p)
                if os.path.exists(tp):
                    touch(tp)
                    self.send_file(tp, "image/jpeg")
                else:
                    self.send_error(404)
            elif u.path == "/asset":
                fp = asset_file(q.get("id", [""])[0])
                if fp:
                    self.send_file(fp, cache="max-age=86400")
                else:
                    self.send_error(404)
            elif u.path == "/api/info":
                self.send_json({"caps": CAPS, "recent": STATE.get("recent", []),
                                "outdir": STATE.get("outdir"), "settings": STATE.get("settings", {}),
                                "bpp": BPP, "quality": QUALITY, "datadir": DATA_DIR})
            elif u.path == "/api/jobs":
                with JOB_LOCK:
                    self.send_json({"jobs": [public_job(JOBS[j]) for j in JOB_ORDER[-40:]]})
            elif u.path == "/api/job":
                j = JOBS.get(q.get("id", [""])[0])
                self.send_json(public_job(j) if j else {"status": "errore", "error": "lavoro non trovato"})
            elif u.path == "/api/ping":
                LAST_PING[0] = time.time()
                WINDOWS[q.get("w", ["?"])[0]] = time.time()
                self.send_json({"ok": True})
            elif u.path == "/api/alive":
                self.send_json({"ok": True})
            else:
                self.send_error(404)
        except Exception as e:
            log("GET error", traceback.format_exc())
            try:
                self.send_json({"error": str(e)}, 500)
            except Exception:
                pass

    def do_POST(self):
        u = urllib.parse.urlparse(self.path)
        q = urllib.parse.parse_qs(u.query)
        if not self.authed(q):
            self.send_error(403)
            return
        try:
            self._wid = q.get("w", ["?"])[0]
            b = self.body()
            r = self.route_post(u.path, b)
            self.send_json(r if r is not None else {"ok": True})
        except Exception as e:
            log("POST error", u.path, traceback.format_exc())
            self.send_json({"error": str(e)}, 500)

    def route_post(self, path, b):
        if path == "/api/pick":
            return {"files": pick("files", b.get("initial"))}
        if path == "/api/pickfolder":
            res = pick("folder", b.get("initial"))
            if not res:
                return {"folder": None, "files": []}
            return {"folder": res[0], "files": list_videos(res[0])}
        if path == "/api/pickoutdir":
            res = pick("folder", b.get("initial"))
            if res:
                STATE["outdir"] = res[0]
                save_state(STATE)
            return {"outdir": res[0] if res else None}
        if path == "/api/probe":
            info = probe(b["path"])
            add_recent([b["path"]])
            info["thumbs"] = os.path.exists(thumb_path(b["path"]))
            info["key"] = file_key(b["path"])
            return info
        if path == "/api/prepare":
            pth = b["path"]
            info = probe(pth)
            mode = b.get("force") or info["mode"]
            if mode == "direct":
                return {"ready": True, "mode": "direct", "src": pth}
            out = os.path.join(CACHE_DIR, f"{mode}_{file_key(pth)}.mp4")
            if os.path.exists(out):
                touch(out)
                return {"ready": True, "mode": mode, "src": out}
            if not FFMPEG:
                raise RuntimeError("Per questo formato serve FFmpeg: esegui installa.bat")
            with JOB_LOCK:
                existing = next((j for j in JOBS.values() if j["kind"] == "prep" and j["out"] == out
                                 and j["status"] in ("in coda", "in corso")), None)
            job = existing or new_job("prep", "Preparazione: " + os.path.basename(pth), {"path": pth, "out": out, "mode": mode})
            return {"ready": False, "mode": mode, "src": out, "job": job["id"]}
        if path == "/api/siblings":
            folder = os.path.dirname(b["path"])
            return {"files": list_videos(folder)}
        if path == "/api/thumbs":
            pth = b["path"]
            if os.path.exists(thumb_path(pth)):
                return {"ready": True}
            if FFMPEG:
                with THUMB_LOCK:
                    if pth not in THUMB_BUSY:
                        THUMB_BUSY.add(pth)
                        threading.Thread(target=make_thumbs, args=(pth, float(b.get("duration") or 1)),
                                         daemon=True).start()
            return {"ready": False}
        if path == "/api/pickimage":
            res = pick("image", b.get("initial"))
            return {"ids": [import_image(p) for p in res]}
        if path == "/api/asset/upload":
            m = re.match(r"data:image/(png|jpeg|jpg|webp|gif|bmp|avif|svg\+xml);base64,(.*)", b.get("data", ""), re.S)
            if not m:
                raise RuntimeError("Immagine non valida")
            ext = {"jpeg": "jpg", "svg+xml": "svg"}.get(m.group(1), m.group(1))
            aid = ("tmp" if b.get("temp") else "") + secrets.token_urlsafe(9).replace("-", "a").replace("_", "b") + "." + ext
            with open(os.path.join(ASSET_DIR, aid), "wb") as f:
                f.write(base64.b64decode(m.group(2)))
            return {"id": aid}
        if path == "/api/export":
            pth = b["path"]
            segs = [s for s in b["segs"] if s["end"] - s["start"] > 0.01]
            if not segs:
                raise RuntimeError("Nessun tratto da esportare")
            for f in b.get("freezes") or []:
                if f.get("png") and not asset_file(f["png"]):
                    raise RuntimeError("Disegno mancante")
            for o in b.get("overlays") or []:
                if o.get("png") and not asset_file(o["png"]):
                    raise RuntimeError("Disegno mancante")
                if o.get("seq") and not seq_dir(o["seq"]):
                    raise RuntimeError("Effetto animato mancante")
            clips = b.get("clips") or None
            if clips:
                for c in clips:
                    if not os.path.isfile(c["path"]):
                        raise RuntimeError("Clip non trovata: " + os.path.basename(c["path"]))
                pth = clips[0]["path"]
            outdir = b.get("outdir") or os.path.dirname(pth)
            if b.get("outdir"):
                STATE["outdir"] = b["outdir"]
            STATE.setdefault("settings", {}).update(b.get("settings") or {})
            save_state(STATE)
            base = os.path.splitext(os.path.basename(pth))[0]
            if b.get("name"):
                base = re.sub(r'[\\/:*?"<>|]', "", b["name"]).strip() or base
            suffix = re.sub(r'[\\/:*?"<>|]', "", (b.get("suffix") or "").strip())
            ids = []
            for pr in b["presets"]:
                name = f"{base}{('_' + suffix) if suffix else ''}_{pr['name']}.mp4"
                job = new_job("export", f"{pr['label']} - {base}",
                              {"path": pth, "clips": clips, "segs": segs, "freezes": b.get("freezes") or [],
                               "overlays": b.get("overlays") or [], "height": pr.get("height"),
                               "codec": b.get("codec", "h264"), "quality": b.get("quality", "normale"),
                               "out": os.path.join(outdir, name)})
                ids.append(job["id"])
            return {"jobs": ids}
        if path == "/api/cancel":
            j = JOBS.get(b["id"])
            if j:
                j["cancel"] = True
                pr = j.get("proc")
                if pr:
                    try:
                        pr.terminate()
                    except Exception:
                        pass
            return {"ok": True}
        if path == "/api/clearjobs":
            with JOB_LOCK:
                for jid in list(JOB_ORDER):
                    if JOBS[jid]["kind"] == "export" and JOBS[jid]["status"] not in ("in coda", "in corso"):
                        JOB_ORDER.remove(jid)
                        JOBS.pop(jid, None)
            return {"ok": True}
        if path == "/api/reveal":
            target = b["path"]
            if IS_WIN:
                if os.path.isfile(target):
                    subprocess.Popen(["explorer", "/select,", os.path.normpath(target)], stdin=subprocess.DEVNULL,
                                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                else:
                    os.startfile(target if os.path.isdir(target) else os.path.dirname(target))
            elif IS_MAC and os.path.exists(target):
                subprocess.Popen(["open", "-R", target] if os.path.isfile(target) else ["open", target],
                                 stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            return {"ok": True}
        if path == "/api/openfile":
            if IS_WIN and os.path.exists(b["path"]):
                os.startfile(b["path"])
            elif IS_MAC and os.path.exists(b["path"]):
                subprocess.Popen(["open", b["path"]], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            return {"ok": True}
        if path == "/api/openwindow":
            page = "editor" if b.get("page") == "editor" else "viewer"
            url = f"{SERVER_URL[0]}/{page}?t={TOKEN}"
            if b.get("file"):
                url += "&file=" + urllib.parse.quote(b["file"])
            open_window(url)
            return {"ok": True}
        if path == "/api/project/get":
            key = file_key(b["path"])
            fp = os.path.join(PROJ_DIR, key + ".json")
            try:
                with open(fp, encoding="utf-8") as f:
                    d = json.load(f)
                d["key"] = key
                return d
            except Exception:
                return {"key": key}
        if path == "/api/project/set":
            fp = os.path.join(PROJ_DIR, file_key(b["path"]) + ".json")
            data = {k: b.get(k) for k in ("segs", "freezes", "overlays")}
            multi = str(b["path"]).startswith("seq:")
            if multi:                       # progetto con più clip: si salva sempre (anche senza tagli)
                data.update(clips=b.get("clips") or [], pname=(b.get("pname") or "Progetto").strip()[:120])
            if not multi and project_is_empty(data):
                if os.path.exists(fp):
                    os.remove(fp)
                return {"ok": True, "empty": True}
            data.update(path=b["path"], name=data.get("pname") or os.path.basename(b["path"]), saved=time.time())
            tmp = fp + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(data, f)
            os.replace(tmp, fp)
            return {"ok": True}
        if path == "/api/projects":
            out = []
            for key, fp, d, vpath in load_projects():
                segs = d.get("segs") or []
                ov = [o for o in (d.get("overlays") or []) if o.get("shapes")]
                fr = d.get("freezes") or []
                clips = d.get("clips") or []
                exists = all(os.path.isfile(c) for c in clips) if clips else bool(vpath and os.path.isfile(vpath))
                out.append({"key": key, "path": vpath, "name": d.get("pname") or d.get("name") or (os.path.basename(vpath) if vpath else "Video sconosciuto"),
                            "clips": len(clips) or 1, "exists": exists, "saved": d.get("saved") or os.path.getmtime(fp),
                            "kept": sum(1 for x in segs if not x.get("del")), "deleted": sum(1 for x in segs if x.get("del")),
                            "freezes": len(fr), "effects": len(ov) + sum(1 for f in fr if f.get("shapes")),
                            "zooms": sum(1 for x in segs if (x.get("z") or 1) > 1 and not x.get("del"))})
            out.sort(key=lambda x: -x["saved"])
            return {"projects": out, "cache_bytes": dir_size(CACHE_DIR), "images_bytes": dir_size(ASSET_DIR)}
        if path == "/api/projects/delete":
            for key in b.get("keys") or []:
                if not re.fullmatch(r"[0-9a-f]{20}", key):
                    continue
                for fp in [os.path.join(PROJ_DIR, key + ".json")] + cache_files_for(key):
                    try:
                        os.remove(fp)
                    except OSError:
                        pass
            gc_assets(120)
            return {"ok": True}
        if path == "/api/storage/clean":
            keep = {file_key(x) for x in (b.get("keep") or [])}
            before = dir_size(CACHE_DIR) + dir_size(ASSET_DIR)
            for fn in os.listdir(CACHE_DIR):
                if not any(k in fn for k in keep):
                    try:
                        os.remove(os.path.join(CACHE_DIR, fn))
                    except OSError:
                        pass
            gc_assets(120)
            return {"freed": max(0, before - dir_size(CACHE_DIR) - dir_size(ASSET_DIR))}
        if path == "/api/ai/status":
            if AI["state"] == "off" and b.get("start"):
                AI["last"] = time.time()
                threading.Thread(target=ai_start, daemon=True).start()
                return {"state": "loading"}
            return {"state": AI["state"], "device": AI["device"], "error": AI["error"]}
        if path == "/api/segment":
            m = re.match(r"data:image/jpeg;base64,(.*)", b.get("data", ""), re.S)
            if not m:
                raise RuntimeError("Fotogramma non valido")
            r = ai_segment(base64.b64decode(m.group(1)))
            return {"mask": r["mask"], "count": r.get("count", 0), "ms": r.get("ms"), "device": AI["device"]}
        if path == "/api/analyze":
            m = re.match(r"data:image/jpeg;base64,(.*)", b.get("data", ""), re.S)
            if not m:
                raise RuntimeError("Fotogramma non valido")
            return ai_analyze(base64.b64decode(m.group(1)))
        if path == "/api/track":
            return ai_track(b)
        if path == "/api/gesture":
            return ai_gesture(b)
        if path == "/api/clip":
            return save_clip(b)
        if path == "/api/seq/upload":
            m = re.match(r"data:image/png;base64,(.*)", b.get("data", ""), re.S)
            if not m:
                raise RuntimeError("Immagine non valida")
            sid = b.get("seq") or ("tmpseq" + secrets.token_hex(8))
            d = os.path.join(ASSET_DIR, sid)
            if not re.fullmatch(r"tmpseq[A-Za-z0-9]{6,30}", sid):
                raise RuntimeError("Sequenza non valida")
            os.makedirs(d, exist_ok=True)
            with open(os.path.join(d, f"{int(b.get('i', 0)):05d}.png"), "wb") as f:
                f.write(base64.b64decode(m.group(1)))
            return {"seq": sid}
        if path == "/api/screenshot":
            m = re.match(r"data:image/png;base64,(.*)", b.get("data", ""), re.S)
            if not m:
                raise RuntimeError("Immagine non valida")
            name = re.sub(r'[\\/:*?"<>|]', "", b.get("name") or "Taglio").strip() or "Taglio"
            fp = unique_path(os.path.join(downloads_dir(), name[:120] + ".png"))
            with open(fp, "wb") as f:
                f.write(base64.b64decode(m.group(1)))
            return {"path": fp}
        if path == "/api/forget":
            STATE["recent"] = [x for x in STATE.get("recent", []) if x not in (b.get("paths") or [])]
            save_state(STATE)
            return {"ok": True}
        if path == "/api/settings":
            STATE.setdefault("settings", {}).update(b)
            save_state(STATE)
            return {"ok": True}
        if path == "/api/bye":
            WINDOWS.pop(self._wid, None)
            BYE_AT[0] = time.time()
            return {"ok": True}
        raise RuntimeError("Percorso sconosciuto")


def list_videos(folder):
    try:
        names = os.listdir(folder)
    except OSError:
        return []
    files = [os.path.join(folder, n) for n in names if os.path.splitext(n)[1].lower() in VIDEO_EXT
             and os.path.splitext(n)[1].lower() != ".gif"]

    def natkey(p):
        return [int(t) if t.isdigit() else t.lower() for t in re.split(r"(\d+)", os.path.basename(p))]
    return sorted(files, key=natkey)


def watchdog():
    while True:
        time.sleep(3)
        now = time.time()
        if jobs_running("export"):
            continue
        # si chiude solo quando TUTTE le finestre sono state chiuse (non per inattivita' o sospensione del PC)
        if not WINDOWS and BYE_AT[0] and now - BYE_AT[0] > 10:
            log("finestre chiuse, uscita")
            os._exit(0)
        if now - LAST_PING[0] > 12 * 3600:
            log("nessun segnale da 12 ore, uscita")
            os._exit(0)


def free_port(pref=48717):
    for p in [pref] + list(range(pref + 1, pref + 40)):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            try:
                s.bind(("127.0.0.1", p))
                return p
            except OSError:
                continue
    return 0


def open_window(url):
    if IS_WIN:
        cands = []
        for env in ("ProgramFiles(x86)", "ProgramFiles", "LOCALAPPDATA"):
            base = os.environ.get(env)
            if base:
                cands.append(os.path.join(base, "Microsoft", "Edge", "Application", "msedge.exe"))
        for env in ("ProgramFiles", "ProgramFiles(x86)", "LOCALAPPDATA"):
            base = os.environ.get(env)
            if base:
                cands.append(os.path.join(base, "Google", "Chrome", "Application", "chrome.exe"))
        prof = os.path.join(DATA_DIR, "finestra")
        for c in cands:
            if os.path.isfile(c):
                subprocess.Popen([c, f"--app={url}", "--start-maximized", f"--user-data-dir={prof}",
                                  "--no-first-run", "--no-default-browser-check", "--autoplay-policy=no-user-gesture-required",
                                  "--enable-features=PlatformHEVCDecoderSupport",
                                  "--disable-features=msEdgeSidebarV2,msUndersideButton,msHubApps"],
                                 stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                return
    webbrowser.open(url)


def main():
    args = [a for a in sys.argv[1:]]
    page = "viewer"
    if "--editor" in args:
        page = "editor"
    file_arg = next((a for a in args if not a.startswith("--")), None)
    if not file_arg and "--viewer" not in args and "--editor" not in args:
        page = "editor"
    # se Taglio e' gia' aperto, usa lo stesso programma in background e apre solo una nuova finestra
    if "--no-window" not in args:
        try:
            with open(SERVER_INFO, encoding="utf-8") as f:
                si = json.load(f)
            import urllib.request
            urllib.request.urlopen(f"http://127.0.0.1:{si['port']}/api/alive?t={si['token']}", timeout=1.5).read()
            url = f"http://127.0.0.1:{si['port']}/{page}?t={si['token']}"
            if file_arg:
                url += "&file=" + urllib.parse.quote(os.path.abspath(file_arg))
            open_window(url)
            return
        except Exception:
            pass
    threading.Thread(target=detect_caps, daemon=True).start()
    threading.Thread(target=worker, args=("export",), daemon=True).start()
    threading.Thread(target=worker, args=("prep",), daemon=True).start()
    threading.Thread(target=housekeeping, daemon=True).start()
    threading.Thread(target=ai_idle_watch, daemon=True).start()
    port = free_port()
    srv = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    srv.daemon_threads = True
    port = srv.server_address[1]
    SERVER_URL[0] = f"http://127.0.0.1:{port}"
    url = f"{SERVER_URL[0]}/{page}?t={TOKEN}"
    if file_arg:
        url += "&file=" + urllib.parse.quote(os.path.abspath(file_arg))
    log("Taglio avviato:", url, "| ffmpeg:", FFMPEG)
    try:
        with open(SERVER_INFO, "w", encoding="utf-8") as f:
            json.dump({"port": port, "token": TOKEN, "pid": os.getpid()}, f)
    except Exception:
        pass
    if "--no-window" not in args:
        threading.Thread(target=watchdog, daemon=True).start()
        threading.Timer(0.1, open_window, args=(url,)).start()
    else:
        print("URL:", url, flush=True)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
