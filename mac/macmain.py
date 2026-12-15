"""Taglio per macOS: stesso programma di Windows, in una finestra nativa (WebKit, come Safari).

- Doppio clic su un video (o "Apri con" > Taglio): si apre il Visualizzatore.
- "Taglio Editor": apre l'editor (stesso programma, un'altra finestra).
- Se Taglio e' gia' aperto, una nuova richiesta apre solo una finestra in piu'.
"""
import json
import os
import sys
import threading
import time
import urllib.parse
import urllib.request

# ---------------------------------------------------------------- motore AI (stesso eseguibile, processo separato)
if "--ai-worker" in sys.argv:
    i = sys.argv.index("--ai-worker")
    cache = sys.argv[i + 1] if len(sys.argv) > i + 1 else None
    res = getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(__file__)))
    aidir = os.environ.get("TAGLIO_AI_DIR") or os.path.join(res, "ai")
    sys.path.insert(0, aidir)
    sys.argv = [os.path.join(aidir, "ai_worker.py")] + ([cache] if cache else [])
    import runpy
    import numpy, PIL.Image, cv2, openvino  # noqa: F401  (per PyInstaller)
    runpy.run_path(os.path.join(aidir, "ai_worker.py"), run_name="__main__")
    sys.exit(0)

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))   # sviluppo: app.py nella cartella sopra
import app  # noqa: E402

WEBVIEW_STARTED = threading.Event()


def page_url(page, file=None):
    url = f"{app.SERVER_URL[0]}/{page}?t={app.TOKEN}"
    if file:
        url += "&file=" + urllib.parse.quote(os.path.abspath(file))
    return url


def open_window(url):
    import webview
    title = "Taglio Editor" if "/editor" in url else "Taglio"
    webview.create_window(title, url, width=1440, height=900, min_size=(900, 600), background_color="#141518",
                          text_select=True)
    if WEBVIEW_STARTED.is_set():
        threading.Timer(1.0, enable_fullscreen).start()


def enable_fullscreen():
    """Il tasto F (schermo intero) del visualizzatore: lo abilito nel motore WebKit."""
    try:
        from AppKit import NSApp
        from PyObjCTools import AppHelper

        def walk(v):
            if v is None:
                return
            if v.className() == "WKWebView" or v.isKindOfClass_(__import__("WebKit").WKWebView):
                try:
                    v.configuration().preferences().setElementFullscreenEnabled_(True)
                except Exception:
                    pass
            for s in v.subviews() or []:
                walk(s)

        def go():
            for w in NSApp.windows():
                walk(w.contentView())
        AppHelper.callAfter(go)
    except Exception as e:
        app.log("fullscreen", e)


def install_open_handler():
    """Video aperti dal Finder mentre Taglio e' gia' in esecuzione."""
    try:
        import objc
        from Foundation import NSObject, NSAppleEventManager, NSURL

        def fourcc(s):
            return int.from_bytes(s.encode("ascii"), "big")

        class OpenHandler(NSObject):
            @objc.signature(b"v@:@@")
            def handleOpen_withReply_(self, event, reply):
                lst = event.paramDescriptorForKeyword_(fourcc("----"))
                if lst is None:
                    return
                for k in range(1, lst.numberOfItems() + 1):
                    d = lst.descriptorAtIndex_(k).coerceToDescriptorType_(fourcc("furl"))
                    if d is None:
                        continue
                    p = NSURL.URLWithString_(d.stringValue()).path()
                    if p:
                        open_window(page_url("viewer", p))

        h = OpenHandler.alloc().init()
        install_open_handler.keep = h
        NSAppleEventManager.sharedAppleEventManager().setEventHandler_andSelector_forEventClass_andEventID_(
            h, b"handleOpen:withReply:", fourcc("aevt"), fourcc("odoc"))
    except Exception as e:
        app.log("open handler", e)


def on_started():
    WEBVIEW_STARTED.set()
    try:
        from PyObjCTools import AppHelper
        AppHelper.callAfter(install_open_handler)
    except Exception as e:
        app.log("callAfter", e)
    time.sleep(1.0)
    enable_fullscreen()


def main():
    args = [a for a in sys.argv[1:] if not a.startswith("-psn")]
    page = "editor" if "--editor" in args else "viewer"
    file_arg = next((a for a in args if not a.startswith("--") and os.path.exists(a)), None)
    headless = "--no-window" in args

    # Taglio gia' aperto? Chiedo a lui una finestra in piu' ed esco.
    if not headless:
        try:
            with open(app.SERVER_INFO, encoding="utf-8") as f:
                si = json.load(f)
            base = f"http://127.0.0.1:{si['port']}"
            urllib.request.urlopen(f"{base}/api/alive?t={si['token']}", timeout=1.5).read()
            req = urllib.request.Request(f"{base}/api/openwindow?t={si['token']}",
                                         data=json.dumps({"page": page, "file": os.path.abspath(file_arg) if file_arg else None}).encode(),
                                         headers={"Content-Type": "application/json"})
            urllib.request.urlopen(req, timeout=5).read()
            return
        except Exception:
            pass

    app.open_window = open_window
    threading.Thread(target=app.detect_caps, daemon=True).start()
    threading.Thread(target=app.worker, args=("export",), daemon=True).start()
    threading.Thread(target=app.worker, args=("prep",), daemon=True).start()
    threading.Thread(target=app.housekeeping, daemon=True).start()
    threading.Thread(target=app.ai_idle_watch, daemon=True).start()
    port = app.free_port()
    srv = app.ThreadingHTTPServer(("127.0.0.1", port), app.Handler)
    srv.daemon_threads = True
    port = srv.server_address[1]
    app.SERVER_URL[0] = f"http://127.0.0.1:{port}"
    try:
        with open(app.SERVER_INFO, "w", encoding="utf-8") as f:
            json.dump({"port": port, "token": app.TOKEN, "pid": os.getpid()}, f)
    except Exception:
        pass
    app.log("Taglio (Mac) avviato:", app.SERVER_URL[0], "| ffmpeg:", app.FFMPEG)
    if headless:
        print("URL:", page_url(page), flush=True)
        srv.serve_forever()
        return
    threading.Thread(target=srv.serve_forever, daemon=True).start()

    import webview
    open_window(page_url(page, file_arg))
    webview.start(on_started, private_mode=False, storage_path=os.path.join(app.DATA_DIR, "webview"))
    # tutte le finestre chiuse: se un'esportazione e' in corso la lascio finire, poi esco
    while app.jobs_running("export"):
        time.sleep(2)
    try:
        os.remove(app.SERVER_INFO)
    except OSError:
        pass
    os._exit(0)


if __name__ == "__main__":
    main()
