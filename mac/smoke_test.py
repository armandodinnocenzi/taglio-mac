"""Prova automatica dell'app compilata (sul Mac di GitHub, senza finestra):
video, miniature, AI (giocatori + postura), esportazione con due clip in fila."""
import base64, json, os, subprocess, sys, time, urllib.request

APP = sys.argv[1]
if APP.endswith(".py"):          # prova senza compilare (sviluppo)
    EXE, FF = [sys.executable, APP], "ffmpeg"
else:
    EXE = [os.path.join(APP, "Contents", "MacOS", "Taglio")]
    FF = os.path.join(APP, "Contents", "Frameworks", "bin", "ffmpeg")
    if not os.path.exists(FF):
        FF = os.path.join(APP, "Contents", "Resources", "bin", "ffmpeg")
T = os.path.abspath("smoke")
os.makedirs(T, exist_ok=True)
ok = True


def step(name, cond, extra=""):
    global ok
    print(("OK   " if cond else "ERRORE ") + name + ("  " + str(extra) if extra else ""), flush=True)
    ok = ok and bool(cond)


# due clip di prova (con audio)
for i, col in enumerate(("testsrc2", "smptebars")):
    subprocess.run([FF, "-hide_banner", "-loglevel", "error", "-y", "-f", "lavfi", "-i", f"{col}=s=1280x720:r=25:d=3",
                    "-f", "lavfi", "-i", "sine=f=440:d=3", "-shortest", "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac",
                    os.path.join(T, f"clip{i}.mp4")], check=True)
subprocess.run([FF, "-hide_banner", "-loglevel", "error", "-y", "-f", "lavfi", "-i", "testsrc2=s=1280x720",
                "-frames:v", "1", os.path.join(T, "frame.jpg")], check=True)

p = subprocess.Popen(EXE + ["--no-window"], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
url = None
t0 = time.time()
while time.time() - t0 < 120:
    line = p.stdout.readline()
    if not line:
        time.sleep(0.2)
        continue
    print("  |", line.rstrip())
    if line.startswith("URL:"):
        url = line.split("URL:")[1].strip()
        break
step("avvio del programma", url)
if not url:
    sys.exit(1)
base, tok = url.split("/viewer?t=")[0], url.split("?t=")[1]


def call(path, body=None, timeout=600):
    data = json.dumps(body or {}).encode()
    req = urllib.request.Request(f"{base}{path}?t={tok}", data=data if body is not None else None,
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode())


time.sleep(3)
c0 = call("/api/probe", {"path": os.path.join(T, "clip0.mp4")})
step("lettura video (ffprobe)", c0.get("duration", 0) > 2.5, f"{c0.get('width')}x{c0.get('height')} {c0.get('fps')} fps")
frame = "data:image/jpeg;base64," + base64.b64encode(open(os.path.join(T, "frame.jpg"), "rb").read()).decode()
call("/api/ai/status", {"start": True})
st = {}
for _ in range(240):
    st = call("/api/ai/status", {})
    if st.get("state") in ("ready", "error"):
        break
    time.sleep(1)
step("motore AI acceso", st.get("state") == "ready", st)
try:
    r = call("/api/segment", {"data": frame})
    step("AI: maschera dei giocatori", "mask" in r, f"{r.get('ms')} ms su {r.get('device')}")
    r = call("/api/analyze", {"data": frame})
    step("AI: analisi del campo", "players" in r, f"modello {r.get('model')}")
except Exception as e:
    step("AI", False, e)
try:
    call("/api/gesture", {"path": os.path.join(T, "clip0.mp4"), "t0": 0.5, "t1": 1.0, "tc": 0.6, "point": [0.5, 0.5]})
    step("AI: postura", True)
except urllib.error.HTTPError as e:
    msg = json.loads(e.read().decode()).get("error", "")
    # nel video di prova non c'e' nessuno: basta che il modello della postura si sia caricato
    step("AI: modello della postura caricato", "Postura non avviata" not in msg and "non installato" not in msg, msg)
try:
    r = call("/api/export", {"path": os.path.join(T, "clip0.mp4"),
                             "clips": [{"path": os.path.join(T, "clip0.mp4"), "off": 0}, {"path": os.path.join(T, "clip1.mp4"), "off": 3.0}],
                             "name": "Prova Mac", "segs": [{"start": 0, "end": 3}, {"start": 3.5, "end": 6}],
                             "freezes": [], "overlays": [], "presets": [{"name": "720p", "label": "720p", "height": 720}],
                             "codec": "h264", "quality": "normale", "outdir": T, "suffix": "", "settings": {}})
    jid = r["jobs"][0]
    for _ in range(300):
        js = json.loads(urllib.request.urlopen(f"{base}/api/jobs?t={tok}", timeout=30).read().decode())["jobs"]
        j = next(x for x in js if x["id"] == jid)
        if j["status"] in ("completato", "errore"):
            break
        time.sleep(1)
    out = j.get("out")
    dur = subprocess.run([FF[:-6] + "ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", out],
                         capture_output=True, text=True).stdout.strip() if out and os.path.exists(out) else ""
    step("esportazione con due clip", j["status"] == "completato" and dur and abs(float(dur) - 5.5) < 0.3,
         f"{j['status']} {j.get('encoder')} durata {dur} {(j.get('error') or '')[-300:]}")
except Exception as e:
    step("esportazione", False, e)
p.terminate()
print("\nRISULTATO:", "TUTTO OK" if ok else "CI SONO ERRORI")
sys.exit(0 if ok else 1)
