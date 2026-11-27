"""Public-link audio download engine for the standalone CloudSeed website.

Requires recent yt-dlp and ffmpeg/ffprobe binaries on the hosting service.
Only operates on allowlisted SoundCloud links supplied by the visitor.
No cookies, credentials, DRM circumvention, or preview-as-full fallback.
"""
from __future__ import annotations

import json
import os
import queue
import re
import shutil
import signal
import subprocess
import threading
import time
import zipfile
from pathlib import Path
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

MAX_TRACKS = 25
MAX_TRACK_DURATION = 2 * 60 * 60
MAX_TRACK_BYTES = 120 * 1024 * 1024
MAX_FINAL_BYTES = 350 * 1024 * 1024
MAX_PROCESS_SECONDS = 8 * 60
SUPPORTED_HOSTS = {"soundcloud.com", "www.soundcloud.com", "m.soundcloud.com", "on.soundcloud.com"}
SKIP_PATHS = {"you", "discover", "search", "charts", "stream", "upload", "settings", "stations", "pages"}


class DownloadError(Exception):
    pass


def normalise_soundcloud_url(raw: str) -> str:
    raw = str(raw or "").strip().strip("<>\"' ")
    try:
        u = urlsplit(raw)
        host = (u.hostname or "").lower()
        if (u.scheme not in ("http", "https") or host not in SUPPORTED_HOSTS
                or u.username or u.password or u.port not in (None, 80, 443)):
            raise ValueError()
        path = u.path.rstrip("/")
        parts = [p for p in path.split("/") if p]
        if host == "on.soundcloud.com":
            if len(parts) < 1:
                raise ValueError()
        elif len(parts) < 2 or parts[0].lower() in SKIP_PATHS:
            raise ValueError()
        # Preserve private-share parameters such as secret_token. Remove tracking
        # parameters, which add noise and do not affect media authorization.
        query = urlencode([(k, v) for k, v in parse_qsl(u.query, keep_blank_values=True)
                           if not (k.lower().startswith("utm_") or k.lower() in
                                   {"si", "fbclid", "gclid", "mc_cid", "mc_eid"})])
        return urlunsplit(("https", host, path, query, ""))
    except (ValueError, UnicodeError):
        raise DownloadError("Paste a valid SoundCloud track or playlist link.")


def safe_name(value: object, fallback: str = "Untitled") -> str:
    s = re.sub(r"[\\/:*?\"<>|\x00-\x1f]", " ", str(value or ""))
    s = re.sub(r"\s+", " ", s).strip(" .")
    return (s or fallback)[:105]


def unique_name(parent: Path, file_name: str) -> Path:
    path = parent / file_name
    stem, ext = path.stem, path.suffix
    i = 2
    while path.exists():
        path = parent / f"{stem} ({i}){ext}"
        i += 1
    return path


def command(args: list[str], timeout: int = MAX_PROCESS_SECONDS, update=None) -> str:
    """Run fixed argv without a shell; enforce timeout even on a silent subprocess."""
    try:
        proc = subprocess.Popen(args, text=True, stdout=subprocess.PIPE,
                                stderr=subprocess.STDOUT, bufsize=1, start_new_session=True)
    except FileNotFoundError as e:
        raise DownloadError("Server download tools are missing. Check deployment logs.") from e
    events = queue.Queue()
    def reader():
        try:
            assert proc.stdout is not None
            for line in proc.stdout:
                events.put(line)
        finally:
            events.put(None)
    threading.Thread(target=reader, daemon=True).start()
    recent: list[str] = []
    deadline = time.monotonic() + timeout
    try:
        while True:
            if time.monotonic() > deadline:
                raise DownloadError("Download timed out. Try a shorter track or playlist.")
            try:
                line = events.get(timeout=0.3)
            except queue.Empty:
                continue
            if line is None:
                break
            recent.append(line.rstrip())
            if len(recent) > 120:
                recent.pop(0)
            if update:
                update(line)
        code = proc.wait(timeout=10)
        if code:
            detail = " ".join(x.strip() for x in recent[-12:] if "ERROR:" in x)
            if not detail:
                detail = recent[-1] if recent else "Unknown source error"
            raise DownloadError(explain_error(detail))
        return "\n".join(recent)
    except subprocess.TimeoutExpired:
        raise DownloadError("Download timed out.")
    finally:
        if proc.poll() is None:
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except (OSError, AttributeError):
                proc.kill()
            proc.wait()


def explain_error(detail: str) -> str:
    message = detail.lower()
    if any(s in message for s in ("drm", "encrypted", "protected")):
        return "This track requires protected playback and cannot be downloaded here."
    if any(s in message for s in ("preview", "30 second", "30-second")):
        return "Only a preview is available. CloudSeed will not save it as a full track."
    if any(s in message for s in ("403", "forbidden", "sign in", "login", "authentication", "401", "unauthorized")):
        return "SoundCloud did not allow this server to access the track (403 or sign-in required)."
    if any(s in message for s in ("429", "rate limit", "too many requests")):
        return "SoundCloud rate-limited the server. Try again later."
    if any(s in message for s in ("404", "not found")):
        return "SoundCloud returned 404. The track may be unavailable, or its metadata endpoint may have changed."
    if any(s in message for s in ("timed out", "timeout", "connection reset", "network is unreachable")):
        return "SoundCloud metadata request timed out or was interrupted. Please retry."
    if any(s in message for s in ("unsupported url", "unable to extract", "client id")):
        return "SoundCloud changed or restricted this link. The server could not resolve it."
    return (detail or "Download failed")[-230:]


def get_info(url: str, flat: bool = False) -> dict:
    """Obtain structured metadata directly, without parsing mixed CLI output.

    The earlier build merged yt-dlp's stderr with stdout, then treated the
    resulting text as JSON. Successful lookups could therefore fail with the
    misleading 'Could not read SoundCloud track details' message.
    """
    try:
        import yt_dlp
    except ImportError as e:
        raise DownloadError("Server metadata tools are missing. Check the deployment build logs.") from e

    options = {
        "quiet": True,
        "no_warnings": True,
        "skip_download": True,
        "noplaylist": not flat,
        "extract_flat": "in_playlist" if flat else False,
        "playlistend": MAX_TRACKS + 1,
        "socket_timeout": 20,
        "retries": 2,
        "fragment_retries": 2,
        "ignoreerrors": False,
        "cachedir": False,
    }
    try:
        with yt_dlp.YoutubeDL(options) as ydl:
            result = ydl.extract_info(url, download=False)
    except Exception as exc:
        # Show known upstream reasons, not a misleading JSON parsing failure.
        # Never expose the full exception: it can contain private share tokens.
        detail = str(exc)
        diagnostic = explain_error(detail)
        if diagnostic == (detail or "Download failed")[-230:]:
            diagnostic = "SoundCloud metadata lookup failed. Check the Render service logs or try another public track."
        print(f"[cloudseed] SoundCloud metadata lookup error: {type(exc).__name__} ({diagnostic})", flush=True)
        raise DownloadError(diagnostic) from exc
    if not isinstance(result, dict):
        raise DownloadError("SoundCloud returned no track details. The track may be private or unavailable.")
    return result


def choose_format(info: dict) -> dict:
    formats = info.get("formats") or []
    candidates = []
    for f in formats:
        if not isinstance(f, dict):
            continue
        ident = str(f.get("format_id") or "")
        note = str(f.get("format_note") or "")
        codec = str(f.get("acodec") or "")
        if not ident or codec == "none":
            continue
        if f.get("has_drm") in (True, "yes", "maybe"):
            continue
        if any(term in f"{ident} {note}".lower() for term in ("preview", "encrypted", "drm", "sample", "hls-aes")):
            continue
        candidates.append(f)
    if not candidates:
        raise DownloadError("No unprotected full-length audio format was found. The track may be preview-only or DRM-protected.")
    # yt-dlp already sorts formats from least to most preferred.
    return candidates[-1]


def quality_label(fmt: dict) -> str:
    codec = str(fmt.get("acodec") or "").strip()
    abr = fmt.get("abr") or fmt.get("tbr")
    if codec in ("", "unknown", "none"):
        codec = "Unknown codec"
    try:
        kbps = f", reported {round(float(abr))} kbps" if abr else ""
    except (ValueError, TypeError):
        kbps = ""
    return f"Source: {codec}{kbps}"  # do not confuse MP3 export bitrate with source quality


def mp3_duration(path: Path) -> float | None:
    try:
        p = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration",
                            "-of", "default=noprint_wrappers=1:nokey=1", str(path)],
                           capture_output=True, text=True, timeout=20)
        return float(p.stdout.strip()) if p.returncode == 0 else None
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return None


def process_track(url: str, target_dir: Path, progress=None) -> tuple[Path, dict, str]:
    info = get_info(url)
    if info.get("_type") == "playlist" or info.get("entries"):
        raise DownloadError("Expected a track but received a playlist.")
    try:
        duration = float(info.get("duration") or 0)
    except (ValueError, TypeError):
        duration = 0
    if duration and duration > MAX_TRACK_DURATION:
        raise DownloadError("This track exceeds the 2-hour limit on free hosting.")
    fmt = choose_format(info)
    artist = safe_name(info.get("artist") or info.get("uploader") or info.get("creator") or "Unknown Artist", "Unknown Artist")
    title = safe_name(info.get("track") or info.get("title") or "Untitled")
    source = quality_label(fmt)
    target_dir.mkdir(parents=True, exist_ok=True)
    stem = f"source-{os.urandom(5).hex()}"
    dest_template = str(target_dir / (stem + ".%(ext)s"))
    args = ["yt-dlp", "--no-playlist", "--no-warnings", "--no-call-home",
            "--socket-timeout", "20", "--retries", "2", "--fragment-retries", "2",
            "--max-filesize", "120M", "--no-overwrites", "--no-part", "--newline",
            "-f", str(fmt["format_id"]), "-x", "--audio-format", "mp3", "--audio-quality", "320K",
            "--add-metadata", "--embed-thumbnail", "--convert-thumbnails", "jpg",
            "--output", dest_template, url]
    def handle_line(line: str) -> None:
        if progress:
            m = re.search(r"\[download\]\s+([\d.]+)%", line)
            if m:
                progress(min(0.95, float(m.group(1)) / 100))
    command(args, timeout=MAX_PROCESS_SECONDS, update=handle_line)
    mp3s = list(target_dir.glob(stem + ".mp3"))
    if not mp3s:
        raise DownloadError("The server could not produce an MP3 file from this audio format.")
    mp3 = mp3s[0]
    if mp3.stat().st_size > MAX_TRACK_BYTES:
        raise DownloadError("Track exceeds the free server's file-size limit (120 MB).")
    got = mp3_duration(mp3)
    if duration > 60 and got is not None and got < max(25, duration * 0.8):
        mp3.unlink(missing_ok=True)
        raise DownloadError("Only a shortened/preview version was retrieved. The incomplete audio was discarded.")
    final = unique_name(target_dir, f"{artist} - {title}.mp3")
    mp3.rename(final)
    # Remove intermediate thumbnails and other temporary files.
    for extra in target_dir.glob(stem + ".*"):
        extra.unlink(missing_ok=True)
    return final, {"artist": artist, "title": title}, source


def normalise_playlist_track_url(candidate: str) -> str:
    """yt-dlp sometimes returns internal SoundCloud API track links in playlists.

    Only allow numeric track endpoints returned by the SoundCloud extractor,
    never arbitrary user-supplied backend URLs.
    """
    try:
        return normalise_soundcloud_url(candidate)
    except DownloadError:
        u = urlsplit(str(candidate))
        if (u.scheme == "https" and u.hostname in ("api-v2.soundcloud.com", "api.soundcloud.com")
                and not u.username and not u.password and u.port in (None, 443)
                and re.fullmatch(r"/tracks/\d+", u.path)):
            return candidate
        raise


def playlist_entries(info: dict) -> tuple[str, list[str]]:
    title = safe_name(info.get("title") or "SoundCloud Playlist", "SoundCloud Playlist")
    items = info.get("entries") or []
    if len(items) > MAX_TRACKS:
        raise DownloadError(f"Free hosting supports up to {MAX_TRACKS} tracks per playlist.")
    urls = []
    for item in items:
        if not isinstance(item, dict):
            continue
        candidate = item.get("webpage_url") or item.get("url")
        if not candidate:
            continue
        try:
            urls.append(normalise_playlist_track_url(candidate))
        except DownloadError:
            raise DownloadError("The playlist contains a track link the server cannot safely resolve.")
    if not urls:
        raise DownloadError("No accessible tracks found in this playlist.")
    return title, urls


def run_download(url: str, workdir: Path, update=None) -> tuple[Path, str, str, str, str]:
    """Return filepath, display name, artist, title and source quality."""
    info = get_info(url, flat=True)
    is_playlist = bool(info.get("entries")) or info.get("_type") == "playlist" or "/sets/" in urlsplit(url).path
    if is_playlist:
        folder, urls = playlist_entries(info)
        playlist_dir = workdir / safe_name(folder)
        playlist_dir.mkdir(parents=True, exist_ok=True)
        qualities = []
        for idx, track_url in enumerate(urls):
            if update:
                update("downloading", (idx + 0.05) / len(urls), f"{idx + 1} of {len(urls)} tracks")
            file, meta, quality = process_track(track_url, playlist_dir,
                progress=lambda fraction, i=idx: update("downloading", (i + fraction) / len(urls), f"{i + 1} of {len(urls)} tracks") if update else None)
            qualities.append(quality)
            if sum(f.stat().st_size for f in playlist_dir.glob("*.mp3")) > MAX_FINAL_BYTES:
                raise DownloadError("Playlist exceeds the 350 MB free-hosting limit.")
        if update:
            update("preparing", 0.98, "Packaging playlist")
        archive = workdir / (safe_name(folder) + ".zip")
        with zipfile.ZipFile(archive, "w", compression=zipfile.ZIP_STORED, allowZip64=True) as z:
            for file in playlist_dir.glob("*.mp3"):
                z.write(file, f"{safe_name(folder)}/{file.name}")
        shutil.rmtree(playlist_dir)
        return archive, archive.name, "Playlist", folder, f"{len(urls)} tracks · Source formats vary"
    if update:
        update("downloading", 0.08, "Retrieving audio")
    file, meta, quality = process_track(url, workdir,
        progress=lambda fraction: update("downloading", fraction, "Converting to MP3") if update else None)
    return file, file.name, meta["artist"], meta["title"], quality
