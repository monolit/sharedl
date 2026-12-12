"""Загрузчик для ShareDL: yt-dlp -> gallery-dl -> og:image.
Вызывается из Kotlin через Chaquopy. Обновления yt-dlp/gallery-dl/yt-dlp-ejs
берутся из PyPI как wheel и подключаются через sys.path (без пересборки APK)."""
import glob
import hashlib
import json
import logging
import os
import re
import shlex
import shutil
import sys
import threading
import time
import types
import uuid
import mimetypes
import urllib.error
import urllib.parse
import urllib.request

HOME = os.environ.get("HOME", ".")
UPD = os.path.join(HOME, "pyupdates")
os.makedirs(UPD, exist_ok=True)

UA = ("Mozilla/5.0 (Linux; Android 14) AppleWebKit/537.36 (KHTML, like Gecko) "
      "Chrome/126.0 Mobile Safari/537.36")
PKGS = {"yt-dlp": "yt_dlp", "gallery-dl": "gallery_dl", "yt-dlp-ejs": "yt_dlp_ejs"}
IMG_RE = re.compile(r"\.(jpe?g|png|webp|gif|bmp)$", re.I)
SKIP_EXT = {".part", ".ytdl", ".json", ".temp", ".tmp", ".description", ".vtt", ".srt"}
AUDIO_EXT = {".m4a", ".mp3", ".opus", ".ogg", ".flac", ".wav", ".aac", ".mka"}
VIDEO_EXT = {".mp4", ".m4v", ".mkv", ".webm", ".mov", ".avi", ".flv", ".wmv", ".3gp", ".ts", ".ogv", ".mpeg", ".mpg"}
ANSI = re.compile(r"\x1b\[[0-9;]*m")
NON_FILE = {
    "application/json", "application/ld+json", "application/xhtml+xml", "application/xml",
    "application/javascript", "application/x-javascript", "application/rss+xml",
    "application/atom+xml", "application/vnd.apple.mpegurl", "application/x-mpegurl",
    "application/dash+xml",
}
_GAL = threading.Lock()  # gallery_dl.config глобальный


class Paused(Exception):
    """Загрузка остановлена пользователем (пауза/отмена)."""


_STOP = set()


def request_stop(job):
    _STOP.add(int(job))


def clear_stop(job):
    _STOP.discard(int(job))


def _check(job):
    if job in _STOP:
        raise Paused()


# ---------- самообновление пакетов ----------

def _vkey(v):
    return tuple(int(x) for x in re.findall(r"\d+", v))


def _dist_version(dist):
    try:
        from importlib.metadata import version
        return version(dist)
    except Exception:
        return None


_BUNDLED = {d: _dist_version(d) for d in PKGS}  # версии, вшитые в APK (до подмены sys.path)


def _whl_version(path):
    return os.path.basename(path).split("-")[1]


def _activate():
    for dist, mod in PKGS.items():
        best = None
        for f in glob.glob(os.path.join(UPD, mod + "-*.whl")):
            if _BUNDLED[dist] and _vkey(_whl_version(f)) <= _vkey(_BUNDLED[dist]):
                try:
                    os.remove(f)  # вшитая версия новее (после обновления APK)
                except OSError:
                    pass
                continue
            if best is None or _vkey(_whl_version(f)) > _vkey(_whl_version(best)):
                best = f
        if best and best not in sys.path:
            sys.path.insert(0, best)


_activate()

def _http_proxy(proxy):
    return proxy if proxy and proxy.startswith("http") else None


def _jar(path):
    if not path or not os.path.exists(path):
        return None
    import http.cookiejar
    jar = http.cookiejar.MozillaCookieJar()
    try:
        jar.load(path, ignore_discard=True, ignore_expires=True)
    except Exception:
        return None
    return jar


def _open(url, proxy=None, timeout=30, headers=None, cookies=None):
    handlers = []
    if _http_proxy(proxy):
        handlers.append(urllib.request.ProxyHandler({"http": proxy, "https": proxy}))
    jar = _jar(cookies)
    if jar is not None:
        handlers.append(urllib.request.HTTPCookieProcessor(jar))
    h = {"User-Agent": UA}
    h.update(headers or {})
    opener = urllib.request.build_opener(*handlers)
    return opener.open(urllib.request.Request(url, headers=h), timeout=timeout)


def _cur_version(mod):
    import importlib
    try:
        return importlib.import_module(mod + ".version").__version__
    except Exception:
        m = importlib.import_module(mod)
        return str(getattr(m, "version", None) or getattr(m, "__version__", "0"))


def _update_one(dist, mod, proxy):
    """Download and activate the latest wheel from PyPI."""
    cur = _cur_version(mod)
    data = json.load(_open(f"https://pypi.org/pypi/{dist}/json", proxy))
    target = data["info"]["version"]
    if _vkey(target) <= _vkey(cur):
        return f"{dist} {cur} (актуально)"
    wheel = next(u for u in data["urls"] if u["packagetype"] == "bdist_wheel")
    blob = _open(wheel["url"], proxy, timeout=120).read()
    if hashlib.sha256(blob).hexdigest() != wheel["digests"]["sha256"]:
        raise ValueError("sha256 не совпал")
    path = os.path.join(UPD, wheel["filename"])
    with open(path + ".tmp", "wb") as f:
        f.write(blob)
    os.replace(path + ".tmp", path)
    for old in glob.glob(os.path.join(UPD, mod + "-*.whl")):
        if old != path:
            os.remove(old)
    _activate()
    import importlib
    for name in list(sys.modules):
        if name == mod or name.startswith(mod + "."):
            del sys.modules[name]
    importlib.invalidate_caches()
    return f"{dist} {cur} → {_cur_version(mod)}"


def update_all(proxy=""):
    out = []
    for dist, mod in PKGS.items():
        try:
            out.append(_update_one(dist, mod, proxy))
        except Exception as e:
            out.append(f"{dist}: ошибка {_short(e)}")
    return "; ".join(out)

# ---------- вспомогательное ----------

def _clean(s):
    return ANSI.sub("", str(s)).strip()


def _short(e):
    lines = [l for l in _clean(e).splitlines() if l.strip()]
    text = lines[-1] if lines else ""
    if not text or text == "None":
        text = type(e).__name__ + (" (no extractor for this URL)" if type(e).__name__ == "NoExtractorError" else "")
    return text[:200]


def _collect(d, audio_only=False):
    out = []
    for root, _, files in os.walk(d):
        for f in files:
            ext = os.path.splitext(f)[1].lower()
            if ext in SKIP_EXT or (audio_only and ext not in AUDIO_EXT):
                continue
            out.append(os.path.join(root, f))
    return sorted(out)


def _env(o):
    if o.get("tmp"):
        os.environ["TMPDIR"] = o["tmp"]
    libs = o.get("ffmpeg_libs")
    if libs:  # ffmpeg запускается как дочерний процесс — ему нужны его .so
        old = os.environ.get("LD_LIBRARY_PATH", "")
        if libs not in old.split(":"):
            os.environ["LD_LIBRARY_PATH"] = libs + (":" + old if old else "")


# ---------- yt-dlp JavaScript ----------
# Do not register an Android WebView challenge provider here. Leave JS-runtime
# discovery and defaults to yt-dlp itself (Deno is its default runtime).
# No EJS remote components are enabled by this app.


# ---------- yt-dlp ----------

class _YLog:
    def __init__(self, cb):
        self.cb = cb
        self.last_error = ""
        self.warnings = []
        self.redirect = ""

    def debug(self, m):
        m = _clean(m)
        mr = re.search(r"Following redirect to (\S+)", m)
        if mr:
            self.redirect = mr.group(1)
        if m.startswith("[debug]") or (m.startswith("[download]") and "%" in m):
            return
        self.cb.onLog(m[:160])

    info = debug

    def warning(self, m):
        m = _clean(m)
        if m:
            self.warnings.append(m)
        self.cb.onLog("⚠ " + m[:160])

    def error(self, m):
        self.last_error = _clean(m)
        self.cb.onLog("✖ " + self.last_error[:200])


def _hook(job, cb):
    seen = {"title": False}

    def h(d):
        _check_ytdlp(job)
        if not seen["title"]:
            t = (d.get("info_dict") or {}).get("title")
            if t:
                seen["title"] = True
                cb.onTitle(str(t))
        if d.get("status") == "downloading":
            total = d.get("total_bytes") or d.get("total_bytes_estimate")
            if total:
                cb.onProgress(100.0 * d.get("downloaded_bytes", 0) / total)
    return h


def _check_ytdlp(job):
    if job in _STOP:
        from yt_dlp.utils import DownloadCancelled
        raise DownloadCancelled("paused")


# обложка: центральный квадрат (как в ручной команде пользователя)
# кавычки внутри нужны: yt-dlp делает shlex.split, а ffmpeg должен получить выражения в '...' (запятые)
_COVER_PPA = "ThumbnailsConvertor:-vf crop=\"'if(gt(ih,iw),iw,ih)':'if(gt(iw,ih),ih,iw)'\""


def _ytdlp_args(out_dir, o, sponsor=True):
    args = ["-o", os.path.join(out_dir, "%(title).120s.%(ext)s"),
            "--windows-filenames", "--no-mtime", "--no-playlist", "--retries", "5",
            "--continue", "--add-metadata"]
    if o.get("impersonate"):
        # Глобальная опция yt-dlp; extractor-args generic:impersonate здесь не подходит.
        args += ["--impersonate", o["impersonate"]]
    if o.get("cookies") and os.path.exists(o["cookies"]):
        args += ["--cookies", o["cookies"]]
    if o.get("ffmpeg") and os.path.exists(o["ffmpeg"]):
        args += ["--ffmpeg-location", o["ffmpeg"]]
    if o.get("proxy"):
        args += ["--proxy", o["proxy"]]
    if o.get("music"):
        args += ["-f", "bestaudio/best", "-x", "--audio-format", o.get("audio_fmt", "m4a"),
                 "--audio-quality", "0", "--embed-thumbnail",
                 "--convert-thumbnails", "png", "--ppa", _COVER_PPA]
    else:
        args += ["-f", "bv*[ext=mp4]+ba[ext=m4a]/b[ext=mp4]/bv*+ba/b",
                 "-S", f"res:{o.get('max_h', 1080)}",
                 "--merge-output-format", "mp4",
                 "--embed-thumbnail", "--convert-thumbnails", "jpg"]
    if sponsor:
        args += ["--sponsorblock-remove", "all"]
    if o.get("extra"):
        try:
            extra_args = shlex.split(o["extra"])
        except ValueError:
            extra_args = []
            # Keep malformed custom arguments from breaking every download.
    else:
        extra_args = []

    # Keep yt-dlp's own JavaScript-runtime defaults. Ignore runtime overrides
    # from old saved arguments, including the removed Android WebView provider.
    filtered_extra = []
    i = 0
    while i < len(extra_args):
        token = extra_args[i]
        if token == "--js-runtimes":
            i += 2 if i + 1 < len(extra_args) else 1
            continue
        if token.startswith("--js-runtimes=") or token == "--no-js-runtimes":
            i += 1
            continue
        filtered_extra.append(token)
        i += 1
    args += filtered_extra
    # Android bundles QuickJS-NG as an executable in nativeLibraryDir. Keep
    # yt-dlp's default Deno preference, with this explicit QuickJS fallback.
    # The companion yt-dlp-ejs package supplies the local challenge scripts;
    # remote component downloads remain disabled for predictable offline use.
    js_runtime = o.get("js_runtime")
    if js_runtime and os.path.isfile(js_runtime) and os.access(js_runtime, os.X_OK):
        args += ["--js-runtimes", f"quickjs:{js_runtime}"]
    args += ["--no-remote-components"]
    return args


def _ytdlp_once(job, url, out_dir, o, cb, sponsor):
    import yt_dlp
    ydl_opts = yt_dlp.parse_options(_ytdlp_args(out_dir, o, sponsor)).ydl_opts
    log = _YLog(cb)
    ydl_opts.update({"logger": log, "progress_hooks": [_hook(job, cb)], "noprogress": True})
    try:
        with yt_dlp.YoutubeDL(ydl_opts) as ydl:
            rc = ydl.download([url])
    except yt_dlp.utils.DownloadCancelled:
        raise Paused()
    # Warnings may contain the only useful explanation (for example a missing
    # YouTube GVS PO Token) when yt-dlp skips every usable video format.
    diagnostic = log.last_error
    if rc and log.warnings:
        diagnostic = "\n".join(x for x in (diagnostic, *log.warnings) if x)
    return rc, diagnostic, log.redirect


def _curl_cffi_available():
    """Проверяет не только наличие пакета, но и загрузку его native-библиотек."""
    try:
        import curl_cffi  # noqa: F401
        return True
    except Exception:
        return False


def _extra_with_youtube_client(extra, client):
    """Заменяет заданный пользователем player_client, сохраняя остальные extractor args."""
    try:
        tokens = shlex.split(extra or "")
    except ValueError:
        tokens = []
    kept = []
    i = 0
    while i < len(tokens):
        token = tokens[i]
        if token == "--extractor-args" and i + 1 < len(tokens):
            value = tokens[i + 1]
            parts = [part for part in value.split(";")
                     if not (part.strip().startswith("youtube:") and "player_client=" in part)]
            if parts:
                kept.extend((token, ";".join(parts)))
            i += 2
            continue
        if token.startswith("--extractor-args="):
            value = token.split("=", 1)[1]
            parts = [part for part in value.split(";")
                     if not (part.strip().startswith("youtube:") and "player_client=" in part)]
            if parts:
                kept.append("--extractor-args=" + ";".join(parts))
            i += 1
            continue
        kept.append(token)
        i += 1
    kept.extend(("--extractor-args", f"youtube:player_client={client}"))
    return shlex.join(kept)


def _is_youtube_url(url):
    host = (urllib.parse.urlsplit(url).hostname or "").lower().rstrip(".")
    return host in ("youtube.com", "www.youtube.com", "m.youtube.com", "music.youtube.com",
                    "youtu.be", "www.youtu.be", "youtube-nocookie.com", "www.youtube-nocookie.com")


def _youtube_video_id(url):
    """Returns a conventional 11-character video ID, or None for incomplete links."""
    p = urllib.parse.urlsplit(url)
    host = (p.hostname or "").lower().rstrip(".")
    video_id = None
    if host in ("youtu.be", "www.youtu.be"):
        video_id = p.path.strip("/").split("/", 1)[0]
    elif host.endswith("youtube.com") or host.endswith("youtube-nocookie.com"):
        if p.path.rstrip("/") == "/watch":
            video_id = (urllib.parse.parse_qs(p.query).get("v") or [None])[0]
        else:
            m = re.match(r"^/(?:shorts|live|embed|v)/([^/?#]+)", p.path)
            if m:
                video_id = m.group(1)
    return video_id if video_id and re.fullmatch(r"[A-Za-z0-9_-]{11}", video_id) else None


def _youtube_link_incomplete(url):
    """Recognizes common YouTube video URL forms that are missing a valid video ID."""
    if not _is_youtube_url(url):
        return False
    p = urllib.parse.urlsplit(url)
    path = p.path.rstrip("/").lower()
    if path == "/watch":
        return _youtube_video_id(url) is None
    if path in ("/shorts", "/live", "/embed"):
        return True
    if path.startswith(("/shorts/", "/live/", "/embed/", "/v/", "/watch/")):
        return _youtube_video_id(url) is None
    if (p.hostname or "").lower().endswith("youtu.be"):
        return _youtube_video_id(url) is None
    return False


def _downloaded_media(out_dir, audio_only=False, youtube_video=False):
    """Return real media outputs, never a thumbnail/sidecar masquerading as a video."""
    files = _collect(out_dir, audio_only=audio_only)
    if audio_only:
        return [f for f in files if os.path.splitext(f)[1].lower() in AUDIO_EXT]
    if youtube_video:
        return [f for f in files if os.path.splitext(f)[1].lower() in VIDEO_EXT]
    return files


def _ytdlp(job, url, out_dir, o, cb, audio, info=None):
    info = {} if info is None else info
    sponsor = o.get("sponsor", True)
    is_youtube = _is_youtube_url(url)

    def run_once(options, use_sponsor):
        rc, err, redirect = _ytdlp_once(job, url, out_dir, options, cb, use_sponsor)
        outputs = _downloaded_media(out_dir, audio_only=audio, youtube_video=is_youtube and not audio)
        if not outputs and not err:
            err = "yt-dlp did not produce a video/audio file (thumbnail and metadata are not media)"
        if not outputs and rc == 0:
            rc = 1
        return rc, err, redirect, outputs

    rc, err, redirect, files = run_once(o, sponsor)
    if rc and sponsor and re.search(r"sponsorblock|ffprobe", err, re.I):
        cb.onLog("SponsorBlock unavailable (ffprobe/API) - retrying without it")
        rc, err, redirect, files = run_once(o, False)

    # Cloudflare often rejects urllib's TLS fingerprint; retry once through curl-cffi.
    if rc and re.search(r"\b403\b|cloudflare|anti.?bot|challenge|impersonation dependency", err, re.I):
        if _curl_cffi_available():
            cb.onLog("Cloudflare/403 detected → retrying with Chrome 131 Android impersonation")
            o["impersonate"] = "chrome131_android"
            try:
                rc, err, redirect, files = run_once(o, sponsor)
                if rc and sponsor and re.search(r"sponsorblock|ffprobe", err, re.I):
                    cb.onLog("SponsorBlock unavailable - retrying impersonated request without it")
                    rc, err, redirect, files = run_once(o, False)
            except Exception as e:
                cb.onLog("Impersonation retry failed: " + _short(e))
        else:
            cb.onLog("Browser impersonation unavailable: curl-cffi is missing or failed to load")

    formats_missing = bool(re.search(
        r"format is not available|only images are available|no video formats|"
        r"n challenge solving failed|challenge solving.*failed|webview.*timed out|"
        r"formats? .*missing|missing a url|gvs po token.*not provided|"
        r"https formats require.*po token|did not produce a video/audio file", err, re.I))
    if rc and is_youtube and formats_missing:
        # Avoid retrying web_embedded: it can run the same challenge again and only
        # exposes videos that are allowed to be embedded. tv_simply also needs GVS PO Token.
        cb.onLog("YouTube: usable stream unavailable → trying tokenless player clients")
        last_err = err
        for client in ("android_vr", "tv"):
            fallback = dict(o)
            fallback["cookies"] = ""  # android_vr does not accept account cookies
            fallback.pop("impersonate", None)
            fallback["extra"] = _extra_with_youtube_client(o.get("extra", ""), client)
            cb.onLog(f"YouTube fallback → {client} (без cookies и SponsorBlock)")
            try:
                rc, err, redirect, files = run_once(fallback, False)
            except Paused:
                raise
            except Exception as e:
                rc, err, redirect, files = 1, _short(e), redirect, []
            if not rc and files:
                break
            last_err = err or last_err
        if rc or not files:
            err = last_err or err

    info["redirect"] = redirect
    files = _downloaded_media(out_dir, audio_only=audio, youtube_video=is_youtube and not audio)
    if not files:
        raise RuntimeError(err or "yt-dlp failed: no media file was produced")
    if rc:
        cb.onLog("⚠ finished with warnings: " + err[:140])
    return files


# ---------- gallery-dl ----------

class _LogH(logging.Handler):
    def __init__(self, cb):
        super().__init__(logging.INFO)
        self.cb = cb

    def emit(self, r):
        try:
            self.cb.onLog(_clean(r.getMessage())[:160])
        except Exception:
            pass


def _gallery(url, out_dir, o, cb):
    from gallery_dl import config, job
    with _GAL:
        config.clear()
        config.set(("extractor",), "base-directory", out_dir)
        config.set(("extractor",), "directory", [])  # плоско, без подпапок
        if o.get("cookies") and os.path.exists(o["cookies"]):
            config.set(("extractor",), "cookies", o["cookies"])
        if o.get("proxy"):
            config.set(("extractor",), "proxy", o["proxy"])
        # Zerochan serves an anti-bot challenge to generic urllib/Chrome UAs.
        # Zerochan expects the exact gallery-dl UA: gallery-dl/<version>.
        try:
            import gallery_dl
            from gallery_dl import version as gallery_version
            version_text = str(getattr(gallery_version, "__version__", "") or
                               getattr(gallery_dl, "__version__", "") or "1.32")
        except Exception:
            version_text = "1.32"
        config.set(("extractor", "zerochan"), "user-agent", f"gallery-dl/{version_text}")
        root = logging.getLogger()
        h, old = _LogH(cb), root.level
        root.addHandler(h)
        root.setLevel(logging.INFO)
        try:
            st = job.DownloadJob(url).run()
            if st:
                cb.onLog(f"gallery-dl finished with status {st}")
        finally:
            root.removeHandler(h)
            root.setLevel(old)


# ---------- прямые ссылки на файлы ----------

def _name_from(cd, url, ctype):
    name = None
    m = re.search(r"filename\*\s*=\s*[^']*'[^']*'([^;]+)", cd or "", re.I)
    if m:
        name = urllib.parse.unquote(m.group(1).strip().strip('"'))
    if not name:
        m = re.search(r'filename\s*=\s*"?([^";]+)"?', cd or "", re.I)
        if m:
            name = m.group(1).strip()
    if not name:
        name = urllib.parse.unquote(os.path.basename(urllib.parse.urlsplit(url).path)) or "file"
    name = re.sub(r'[\\/:*?"<>|\x00-\x1f]', "_", name).strip(" .")[:150] or "file"
    if not os.path.splitext(name)[1] and ctype:
        ext = mimetypes.guess_extension(ctype)
        if ext:
            name += ext
    return name


def _probe(url, o):
    """Выясняет, ведёт ли ссылка прямо на файл. None — не удалось/не файл."""
    try:
        r = _open(url, o.get("proxy"), 8, {"Range": "bytes=0-0"}, o.get("cookies"))
    except Exception:
        return None
    try:
        h = r.headers
        ctype = (h.get("Content-Type") or "").split(";")[0].strip().lower()
        cd = h.get("Content-Disposition") or ""
        is_file = bool(re.search(r"attachment", cd, re.I)) or (
            bool(ctype) and not ctype.startswith("text/") and ctype not in NON_FILE)
        if not is_file:
            return None
        return {"name": _name_from(cd, r.geturl(), ctype), "ctype": ctype}
    finally:
        try:
            r.close()
        except Exception:
            pass


def _fetch(job, url, out_dir, o, cb, probe=None, name=None, default_ext=None):
    """Скачивание файла с докачкой (.part + Range) и поддержкой паузы."""
    name = name or (probe or {}).get("name") or _name_from("", url, "")
    if default_ext and not os.path.splitext(name)[1]:
        name += default_ext
    cb.onTitle(name)
    path = os.path.join(out_dir, name)
    part = path + ".part"
    have = os.path.getsize(part) if os.path.exists(part) else 0
    try:
        r = _open(url, o.get("proxy"), 30, {"Range": f"bytes={have}-"} if have else None, o.get("cookies"))
    except urllib.error.HTTPError as e:
        if e.code == 416 and have:  # уже докачано
            os.replace(part, path)
            return
        raise
    with r:
        length = r.headers.get("Content-Length")
        if getattr(r, "status", 200) == 206:
            mode, total = "ab", (have + int(length) if length else None)
        else:
            mode, have, total = "wb", 0, (int(length) if length else None)
        done = have
        with open(part, mode) as f:
            while True:
                _check(job)
                chunk = r.read(256 * 1024)
                if not chunk:
                    break
                f.write(chunk)
                done += len(chunk)
                if total:
                    cb.onProgress(100.0 * done / total)
    os.replace(part, path)


class _Bar:
    """Подмена tqdm.rich для libdl: прогресс и пауза вместо консольного бара."""

    def __init__(self, job, cb, total):
        self.job, self.cb, self.total, self.done = job, cb, total or 0, 0

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def update(self, n=1):
        self.done += n
        _check(self.job)
        if self.total:
            self.cb.onProgress(100.0 * self.done / self.total)

    def set_description(self, d=None, *a, **k):
        if d:
            self.cb.onTitle(str(d))

    def set_postfix(self, *a, **k):
        pass


def _libdl(job, url, out_dir, o, cb):
    """Экспериментально: libdl (github.com/monolit/libdl) для прямых ссылок."""
    sys.modules.setdefault("tqdm", types.ModuleType("tqdm"))
    shim = types.ModuleType("tqdm.rich")
    shim.trange = lambda *a, **k: _Bar(job, cb, a[0] if a else 0)
    sys.modules["tqdm.rich"] = shim
    import libdl
    libdl.download(url, path=out_dir, headers={"User-Agent": libdl.USERAGENT})


def _file(job, url, out_dir, o, cb, probe=None):
    if o.get("libdl"):
        try:
            cb.onLog("libdl (experimental)")
            return _libdl(job, url, out_dir, o, cb)
        except Paused:
            raise
        except Exception as e:
            cb.onLog("libdl: " + _short(e) + " -> built-in downloader")
    _fetch(job, url, out_dir, o, cb, probe)


# ---------- запросы страниц через сетевой слой yt-dlp ----------

def _page_get(url, o, limit=1_500_000, headers=None):
    """GET как у экстракторов yt-dlp (его заголовки + cookies). -> (итоговый_url, текст)."""
    try:
        import yt_dlp
        from yt_dlp.networking import Request
        params = {"quiet": True, "no_warnings": True}
        if o.get("cookies") and os.path.exists(o["cookies"]):
            params["cookiefile"] = o["cookies"]
        if o.get("proxy"):
            params["proxy"] = o["proxy"]
        if o.get("impersonate"):
            params["impersonate"] = o["impersonate"]
        with yt_dlp.YoutubeDL(params) as ydl:
            r = ydl.urlopen(Request(url, headers=headers or {}))
            try:
                body = r.read(limit) if limit else b""
            finally:
                r.close()
            return r.url, body.decode("utf-8", "ignore")
    except Exception:
        if o.get("impersonate"):
            raise
        r = _open(url, o.get("proxy"), 20, headers, o.get("cookies"))
        try:
            body = r.read(limit) if limit else b""
            return r.geturl(), body.decode("utf-8", "ignore")
        finally:
            r.close()


# ---------- короткие/«share»-ссылки ----------

def _needs_resolve(url):
    p = urllib.parse.urlsplit(url)
    host, path = (p.hostname or "").lower(), p.path
    return (host == "share.google"
            or (host.endswith("facebook.com") and path.startswith("/share/"))
            or host in ("fb.watch", "fb.me", "t.co", "redd.it")
            or (host.endswith("reddit.com") and re.match(r"^/(?:r|u|user)/[^/]+/s/[A-Za-z0-9]+", path) is not None)
            or ((host.endswith("threads.com") or host.endswith("threads.net")) and path.startswith("/share")))


def _resolve(url, o):
    """Идёт по редиректам и возвращает итоговый адрес (если не упёрлись в страницу входа)."""
    try:
        final, _ = _page_get(url, o, limit=0)
    except urllib.error.HTTPError as e:
        final = e.geturl() or url
    except Exception:
        return url
    if re.search(r"/login|/checkpoint|/accounts/login", final):
        return url
    return final


# ---------- посты YouTube с картинками ----------

YT_POST = re.compile(r"youtube\.com/(?:post/|[^?#]*community\?[^#]*\blb=)", re.I)


def _yt_initial_data(page):
    i = page.find("ytInitialData")
    while i != -1:
        j = page.find("{", i)
        if j == -1:
            return None
        try:
            return json.JSONDecoder().raw_decode(page[j:])[0]
        except ValueError:
            i = page.find("ytInitialData", i + 1)
    return None


def _collect_images(node, in_img=False, out=None):
    """Самые крупные превью из *ImageRenderer (backstageImageRenderer и т.п.); аватары автора не трогаем."""
    out = [] if out is None else out
    if isinstance(node, dict):
        for k, v in node.items():
            if k == "thumbnails" and in_img and isinstance(v, list):
                best = max((t for t in v if isinstance(t, dict) and t.get("url")),
                           key=lambda t: (t.get("width") or 0) * (t.get("height") or 0), default=None)
                if best:
                    out.append(best["url"])
            else:
                _collect_images(v, in_img or k.endswith("ImageRenderer"), out)
    elif isinstance(node, list):
        for x in node:
            _collect_images(x, in_img, out)
    return out


def _youtube_post(job, url, out_dir, o, cb):
    _, page = _page_get(url, o, 3_000_000, {"Accept-Language": "en-US,en;q=0.9"})
    data = _yt_initial_data(page)
    if not data:
        return []
    imgs = []
    for u in _collect_images(data):
        u = re.sub(r"=[sw]\d+[^/]*$", "=s0", u)  # оригинальный размер
        if u not in imgs:
            imgs.append(u)
    for i, u in enumerate(imgs, 1):
        cb.onLog(f"YouTube post image {i}/{len(imgs)}")
        _fetch(job, u, out_dir, o, cb, name=f"{uuid.uuid4()}.jpg")
    return _collect(out_dir)


# ---------- og:video / og:image как последний вариант ----------

def _og_media(url, o, allow_image=True):
    import html
    _, page = _page_get(url, o, 1_500_000)
    vids, imgs, tw = [], [], []
    for tag in re.findall(r"<meta\b[^>]*>", page, re.I):
        pm = re.search(r'(?:property|name)=["\']([^"\']+)["\']', tag, re.I)
        cm = re.search(r'content=["\']([^"\']*)["\']', tag, re.I)
        if not pm or not cm:
            continue
        key, val = pm.group(1).lower(), html.unescape(cm.group(1))
        if not val.startswith("http"):
            continue
        if key in ("og:video", "og:video:url", "og:video:secure_url", "twitter:player:stream"):
            vids.append(val)
        elif key in ("og:image", "og:image:url", "og:image:secure_url"):
            imgs.append(val)
        elif key in ("twitter:image", "twitter:image:src"):
            tw.append(val)
    media = vids[:1] or (imgs or tw if allow_image else [])
    return list(dict.fromkeys(media))



# ---------- HoYoLAB / QooApp Notes ----------

def _image_urls_from_html(page):
    """Extract image candidates from HTML attributes and srcset without requiring an HTML parser."""
    import html
    found = []
    for tag in re.findall(r"<(?:img|source)\b[^>]*>", page, re.I):
        for attr in ("src", "data-src", "data-original", "data-lazy-src", "srcset"):
            m = re.search(r"\b" + attr + r"\s*=\s*['\"]([^'\"]+)['\"]", tag, re.I)
            if not m:
                continue
            value = html.unescape(m.group(1)).replace("\\/", "/")
            candidates = re.split(r"\s*,\s*", value) if attr == "srcset" else [value]
            for item in candidates:
                u = item.strip().split()[0] if item.strip() else ""
                if u.startswith("//"):
                    u = "https:" + u
                if u.startswith("http"):
                    found.append(u)
    # Lazy-loaded page data frequently stores escaped image URLs outside img tags.
    for raw in re.findall(r'https?:\\?/\\?/[^\"\'\s<>]+', page):
        u = html.unescape(raw).replace("\\/", "/").rstrip("\\,;)")
        if re.search(r"\.(?:jpe?g|png|webp|gif)(?:[?#]|$)", u, re.I):
            found.append(u)
    return list(dict.fromkeys(found))


def _download_image_candidates(job, urls, out_dir, o, cb, prefix):
    saved = []
    for i, u in enumerate(dict.fromkeys(urls), 1):
        path = urllib.parse.urlsplit(u).path
        ext = os.path.splitext(path)[1].lower()
        if ext not in (".jpg", ".jpeg", ".png", ".webp", ".gif", ".bmp"):
            ext = ".jpg"
        cb.onLog(f"{prefix} image {i}/{len(set(urls))}")
        before = set(_collect(out_dir))
        try:
            _fetch(job, u, out_dir, o, cb, name=f"{prefix.lower()}_{i}_{uuid.uuid4().hex[:8]}{ext}")
            saved.extend(x for x in _collect(out_dir) if x not in before)
        except Paused:
            raise
        except Exception as e:
            cb.onLog(f"{prefix} image {i}: {_short(e)}")
    return saved


def _hoyolab_post(job, url, out_dir, o, cb):
    host = (urllib.parse.urlsplit(url).hostname or "").lower()
    m = re.search(r"/article/(\d+)", urllib.parse.urlsplit(url).path)
    if not m or not host.endswith("hoyolab.com"):
        return []
    post_id = m.group(1)
    api = "https://bbs-api-os.hoyolab.com/community/post/wapi/getPostFull?post_id=" + post_id
    headers = {
        "Accept": "application/json, text/plain, */*",
        "Origin": "https://www.hoyolab.com",
        "Referer": url,
        "x-rpc-client_type": "4",
        "x-rpc-language": "en-us",
        "User-Agent": "Mozilla/5.0 (Linux; Android 14) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0 Mobile Safari/537.36",
    }
    _, body = _page_get(api, o, 5_000_000, headers)
    data = json.loads(body)
    if data.get("retcode", 0) not in (0, None):
        raise RuntimeError("HoYoLAB API: " + str(data.get("message") or data.get("retcode")))
    wrapper = (data.get("data") or {}).get("post") or {}
    post = wrapper.get("post") if isinstance(wrapper, dict) else {}
    post = post if isinstance(post, dict) else {}
    candidates = []
    for key in ("content", "structured_content", "meta_content"):
        value = post.get(key)
        if isinstance(value, str):
            candidates.extend(_image_urls_from_html(value))
            if key == "structured_content":
                try:
                    candidates.extend(_walk_image_fields(json.loads(value)))
                except Exception:
                    pass
    candidates.extend(_walk_image_fields(wrapper))
    candidates = [u for u in candidates if not re.search(r"(?:avatar|/icon/|/emoticon/)", urllib.parse.urlsplit(u).path, re.I)]
    if not candidates:
        cb.onLog("HoYoLAB: article API returned no downloadable images")
        return []
    return _download_image_candidates(job, candidates, out_dir, o, cb, "HoYoLAB")


def _walk_image_fields(node, key=""):
    out = []
    if isinstance(node, dict):
        for k, value in node.items():
            lk = str(k).lower()
            if any(x in lk for x in ("avatar", "icon", "user")):
                continue
            if isinstance(value, str) and value.startswith("http") and (
                "image" in lk or "img" in lk or lk in ("url", "cover")
            ):
                if re.search(r"\.(?:jpe?g|png|webp|gif)(?:[?#]|$)", value, re.I) or "upload-bbs" in value:
                    out.append(value)
            else:
                out.extend(_walk_image_fields(value, lk))
    elif isinstance(node, list):
        for value in node:
            out.extend(_walk_image_fields(value, key))
    return out


def _qooapp_note(job, url, out_dir, o, cb):
    p = urllib.parse.urlsplit(url)
    host = (p.hostname or "").lower()
    if not host.endswith("qoo-app.com") or not re.search(r"/note/\d+", p.path):
        return []
    final, page = _page_get(url, o, 5_000_000, {"Accept-Language": "en-US,en;q=0.9"})
    if re.search(r"/(?:login|users/sign_in)", final, re.I):
        cb.onLog("QooApp Notes: page requires login")
        return []
    candidates = _image_urls_from_html(page)
    # Include article's OpenGraph image; omit common UI/avatar assets.
    og = _og_media(url, o, allow_image=True)
    candidates = list(dict.fromkeys(og + candidates))
    filtered = []
    for u in candidates:
        path = urllib.parse.urlsplit(u).path.lower()
        if any(x in path for x in ("avatar", "profile", "logo", "icon", "emoji", "badge")):
            continue
        if re.search(r"\.(?:jpe?g|png|webp|gif|bmp)(?:$|[?#])", path) or any(
            x in path for x in ("image", "upload", "media", "note")
        ):
            filtered.append(u)
    if not filtered:
        cb.onLog("QooApp Notes: no image URLs found in the returned page")
        return []
    return _download_image_candidates(job, filtered, out_dir, o, cb, "QooApp")


# ---------- Threads ----------

def _is_threads(url):
    host = (urllib.parse.urlsplit(url).hostname or "").lower()
    return host.endswith("threads.com") or host.endswith("threads.net")


def _best_url(cands):
    c = [x for x in cands if isinstance(x, dict) and x.get("url")]
    return max(c, key=lambda x: (x.get("width") or 0) * (x.get("height") or 0))["url"] if c else None


def _post_media(post):
    """[(url, ext)] из поста Threads/Instagram-формата: видео приоритетнее картинки, карусель — по элементам."""
    out = []
    for it in (post.get("carousel_media") or [post]):
        vv = it.get("video_versions")
        if vv:
            u = _best_url(vv)
            if u:
                out.append((u, ".mp4"))
                continue
        u = _best_url((it.get("image_versions2") or {}).get("candidates") or [])
        if u:
            out.append((u, ".jpg"))
    return out


def _find_post(node, code):
    if isinstance(node, dict):
        if node.get("code") == code and any(k in node for k in ("image_versions2", "video_versions", "carousel_media")):
            if _post_media(node):
                return node
        for v in node.values():
            r = _find_post(v, code)
            if r:
                return r
    elif isinstance(node, list):
        for v in node:
            r = _find_post(v, code)
            if r:
                return r
    return None


def _threads_post(job, url, out_dir, o, cb):
    m = re.search(r"/post/([A-Za-z0-9_-]+)", urllib.parse.urlsplit(url).path)
    if not m:
        return []
    code = m.group(1)
    final, page = _page_get(url, o, 4_000_000, {"Accept-Language": "en-US,en;q=0.9"})
    if re.search(r"/login", final):
        cb.onLog("Threads asks to log in - sign in via browser (Settings -> Cookies)")
        return []
    post = None
    for blob in re.findall(r'<script[^>]*type="application/json"[^>]*>(.*?)</script>', page, re.S):
        try:
            data = json.loads(blob)
        except ValueError:
            continue
        post = _find_post(data, code)
        if post:
            break
    if not post:
        cb.onLog("Threads: post data not found in page")
        return []
    media = _post_media(post)
    for i, (u, ext) in enumerate(media, 1):
        cb.onLog(f"Threads media {i}/{len(media)}")
        _fetch(job, u, out_dir, o, cb, name=f"threads_{code}_{i}{ext}")
    return _collect(out_dir)


# ---------- маршрутизация ----------

def _gallery_first(url):
    """gallery-dl знает ссылку, а yt-dlp — нет (только общий Generic): сразу идём в gallery-dl."""
    try:
        from gallery_dl import extractor as gx
        if gx.find(url) is None:
            return False
        from yt_dlp.extractor import gen_extractor_classes
        return not any(c.suitable(url) for c in gen_extractor_classes() if c.ie_key() != "Generic")
    except Exception:
        return False


def _is_zerochan_url(url):
    host = (urllib.parse.urlsplit(url).hostname or "").lower().rstrip(".")
    return host == "zerochan.net" or host.endswith(".zerochan.net")


def _cookie_status(path, host):
    """none / valid / expired / unreadable для cookies, реально относящихся к host."""
    if not path or not os.path.isfile(path):
        return "none"
    now = int(time.time())
    expiries = []
    try:
        with open(path, encoding="utf-8", errors="ignore") as f:
            for raw in f:
                line = raw.rstrip("\r\n")
                if line.startswith("#HttpOnly_"):
                    line = line[len("#HttpOnly_"):]
                elif not line or line.startswith("#"):
                    continue
                fields = line.split("\t")
                if len(fields) < 7:
                    continue
                domain = fields[0].lstrip(".").lower()
                if not domain or not (host == domain or host.endswith("." + domain)):
                    continue
                try:
                    expires = int(fields[4])
                except ValueError:
                    expires = 0
                expiries.append(expires)
    except OSError:
        return "unreadable"
    if not expiries:
        return "none"
    # expiry=0 — session cookie, она не считается просроченной.
    if any(exp == 0 or exp > now for exp in expiries):
        return "valid"
    return "expired"


def _blocked_hint(url, info, o, cb):
    """Сайт ответил 401/403/429 или «Blocked»; не объявляем cookies просроченными без проверки."""
    errs = " ".join(info.get("errors", []))
    if not re.search(r"\b(401|403|429)\b|blocked|log in|login|cloudflare", errs, re.I):
        return
    host = (urllib.parse.urlsplit(url).hostname or "this site").lower()
    status = _cookie_status(o.get("cookies"), host)
    if status == "valid":
        cookie_hint = ("Cookies for this domain are present, but the site rejected the request; "
                       "re-import them from an active browser session. ")
    elif status == "expired":
        cookie_hint = "Stored cookies for this domain appear expired; sign in again in the browser. "
    elif status == "unreadable":
        cookie_hint = "Could not read the cookies file; check it in Settings -> Cookies. "
    else:
        cookie_hint = "No cookies for this domain were found; sign in via browser (Settings -> Cookies). "
    cb.onLog(f"⚠ {host} blocked the request. " + cookie_hint
             + "If a VPN/proxy is enabled, try another connection or proxy.")


def _chain(job, url, out_dir, o, cb, steps, info):
    files = []
    is_youtube_video_page = _is_youtube_url(url) and not YT_POST.search(url)
    for step in steps:
        try:
            if step == "ytdlp":
                files = _ytdlp(job, url, out_dir, o, cb, False, info)
            else:
                cb.onLog("gallery-dl")
                _gallery(url, out_dir, o, cb)
                files = (_downloaded_media(out_dir, youtube_video=True)
                         if is_youtube_video_page else _collect(out_dir))
        except Paused:
            raise
        except Exception as e:
            cb.onLog(f"{'yt-dlp' if step == 'ytdlp' else 'gallery-dl'}: " + _short(e))
            info.setdefault("errors", []).append(str(e))
        if files:
            break
    return files


def _og_step(job, url, out_dir, o, cb, info=None):
    try:
        # YouTube video pages expose og:image even when yt-dlp failed to obtain a
        # stream. Never report a thumbnail as a successful video download.
        is_youtube_page = _is_youtube_url(url)
        media = _og_media(url, o, allow_image=not is_youtube_page)
        if is_youtube_page and not media:
            cb.onLog("YouTube: thumbnail fallback skipped (video stream unavailable)")
        host = (urllib.parse.urlsplit(url).hostname or "page").replace("www.", "").replace(".", "_")
        for i, u in enumerate(media, 1):
            cb.onLog(f"og:media {i}/{len(media)}")
            ext = ".mp4" if re.search(r"\.mp4(\?|$)", u) else ".jpg"
            _fetch(job, u, out_dir, o, cb, name=f"{uuid.uuid4()}{ext}")
        return (_downloaded_media(out_dir, youtube_video=True)
                if is_youtube_page else _collect(out_dir))
    except Paused:
        raise
    except Exception as e:
        cb.onLog("og:media: " + _short(e))
        if info is not None:
            info.setdefault("errors", []).append(str(e))
        return []


def _is_reddit(url):
    h = (urllib.parse.urlsplit(url).hostname or "").lower()
    return h == "redd.it" or h.endswith("reddit.com")


def _reddit_media(url, o):
    """Картинки/галерея поста Reddit из его JSON. Пусто, если пост не про картинки (видео и т.п.)."""
    m = re.search(r"(/r/[^/]+/comments/[a-z0-9]+)", urllib.parse.urlsplit(url).path, re.I)
    if not m:
        return []
    _, body = _page_get("https://www.reddit.com" + m.group(1) + ".json?raw_json=1", o, 3_000_000,
                        {"Accept": "application/json"})
    p = json.loads(body)[0]["data"]["children"][0]["data"]
    p = (p.get("crosspost_parent_list") or [p])[0]
    out = []
    if p.get("is_gallery"):
        meta = p.get("media_metadata") or {}
        for it in (p.get("gallery_data") or {}).get("items", []):
            sz = (meta.get(it.get("media_id")) or {}).get("s") or {}
            u = sz.get("u") or sz.get("gif")
            if u:
                out.append(u)
    else:
        u = p.get("url_overridden_by_dest") or p.get("url") or ""
        if IMG_RE.search(urllib.parse.urlsplit(u).path):
            out.append(u)
    return out


def _reddit_post(job, url, out_dir, o, cb):
    media = _reddit_media(url, o)
    for i, u in enumerate(media, 1):
        cb.onLog(f"Reddit image {i}/{len(media)}")
        ext = os.path.splitext(urllib.parse.urlsplit(u).path)[1].lower()
        if ext not in (".jpg", ".jpeg", ".png", ".gif", ".webp"):
            ext = ".jpg"
        _fetch(job, u, out_dir, o, cb, name=f"{uuid.uuid4()}{ext}")
    return _collect(out_dir) if media else []


def _page(job, url, out_dir, o, cb):
    if _needs_resolve(url):
        final = _resolve(url, o)
        if final != url:
            cb.onLog("Resolved: " + final)
            url = final
        else:
            cb.onLog("Share link not resolved here - letting yt-dlp follow redirects")
    files = []
    host = (urllib.parse.urlsplit(url).hostname or "").lower()
    if host.endswith("hoyolab.com") and re.search(r"/article/\d+", urllib.parse.urlsplit(url).path):
        try:
            files = _hoyolab_post(job, url, out_dir, o, cb)
        except Paused:
            raise
        except Exception as e:
            cb.onLog("HoYoLAB: " + _short(e))
    if not files and host.endswith("qoo-app.com") and re.search(r"/note/\d+", urllib.parse.urlsplit(url).path):
        try:
            files = _qooapp_note(job, url, out_dir, o, cb)
        except Paused:
            raise
        except Exception as e:
            cb.onLog("QooApp Notes: " + _short(e))
    if not files and _is_threads(url):
        try:
            files = _threads_post(job, url, out_dir, o, cb)
        except Paused:
            raise
        except Exception as e:
            cb.onLog("threads: " + _short(e))
    if not files and _is_reddit(url):
        try:
            files = _reddit_post(job, url, out_dir, o, cb)
        except Paused:
            raise
        except Exception as e:
            cb.onLog("reddit: " + _short(e))
    if not files and YT_POST.search(url):
        try:
            files = _youtube_post(job, url, out_dir, o, cb)
        except Paused:
            raise
        except Exception as e:
            cb.onLog("youtube post: " + _short(e))
    info = {}
    zerochan = _is_zerochan_url(url)
    if not files:
        if zerochan:
            steps = ["gallery"]
        else:
            steps = ["gallery", "ytdlp"] if _gallery_first(url) else ["ytdlp", "gallery"]
        files = _chain(job, url, out_dir, o, cb, steps, info)
    # yt-dlp сам прошёл по редиректу (например, facebook.com/share/... -> пост): пробуем gallery-dl и og уже по нему
    target = info.get("redirect") or ""
    if not files and target and target != url:
        cb.onLog("Retrying with redirect target")
        if YT_POST.search(target):
            try:
                files = _youtube_post(job, target, out_dir, o, cb)
            except Paused:
                raise
            except Exception as e:
                cb.onLog("youtube post: " + _short(e))
        if not files:
            files = _chain(job, target, out_dir, o, cb, ["gallery"], info)
        if not files:
            files = _og_step(job, target, out_dir, o, cb, info)
    if not files and not zerochan:
        files = _og_step(job, url, out_dir, o, cb, info)
    if not files:
        _blocked_hint(url, info, o, cb)
    return files


# ---------- точка входа ----------

def download(job, url, out_dir, opts_json, cb):
    """Возвращает JSON-список путей скачанных файлов. Paused — пауза/отмена."""
    job = int(job)
    o = json.loads(opts_json)
    os.makedirs(out_dir, exist_ok=True)
    _env(o)
    url = url.strip()
    music = bool(o.get("music"))
    _check(job)

    if _youtube_link_incomplete(url):
        raise RuntimeError("Incomplete YouTube link: video ID is missing. Copy the full Shorts/watch URL.")

    if IMG_RE.search(urllib.parse.urlsplit(url).path):
        _file(job, url, out_dir, o, cb)
        files = _collect(out_dir)
    else:
        probe = None if music else _probe(url, o)
        if probe:
            cb.onLog("Direct file link: " + probe["name"])
            _file(job, url, out_dir, o, cb, probe)
            files = _collect(out_dir)
        elif music:
            files = _ytdlp(job, url, out_dir, o, cb, True)  # ошибки пробрасываем наверх
        else:
            files = _page(job, url, out_dir, o, cb)

    if not files:
        raise RuntimeError("Nothing downloaded")
    return json.dumps(files)
