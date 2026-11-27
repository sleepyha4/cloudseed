# CloudSeed — Standalone Website (No Chrome extension)

This is a new standalone web build, derived from the existing CloudSeed website styling. Users only need to open the website, paste a SoundCloud track/playlist URL and select **Download**. The server prepares a file, then the page initiates the browser's normal download. A **Save file** button remains as a fallback.

**Status: experimental.** The standalone website and API are locally testable. Public SoundCloud extraction has **not been end-to-end verified from the hosted service**. Upstream authentication, IP blocking and format changes may stop particular tracks. It does not support DRM, Go+, preview-only media, Spotify, or account-specific audio.

## Deploy on Render free (one website for everyone)

1. Make a free account at [GitHub](https://github.com) if needed. Create a new **private** repository named `cloudseed-web` (or public if you prefer). Upload **the contents of this ZIP** to the repository root. `Dockerfile`, `app.py`, `downloader.py`, `static/` and `render.yaml` must all be at the top level, not inside a parent folder.
2. Open **[Render Dashboard](https://dashboard.render.com/)**, create a free account, select **New → Blueprint**, and connect the GitHub repository. Render should detect `render.yaml` and configure the **Free** web service. If Render asks for payment or a paid plan, **stop** rather than enabling charges.
3. Deploy and visit the provided `https://cloudseed-web-...onrender.com` URL. Share that URL with users. They require **no account, extension, installation, API key or separate website**.
4. Paste a SoundCloud track URL and click Download. The page queues work and the finished MP3 should save automatically; if the browser blocks automatic downloads, select **Save file**. Playlists produce a ZIP containing a playlist folder.

> Render's free web services have limited CPU, memory, outbound bandwidth, free monthly instance hours, and may spin down after inactivity. Files are temporary and can disappear on a restart. This is a testing/small-group deployment, not a production-scale streaming service. Free usage may be limited or suspended; check Render's current pricing before deployment.

**Not for Cloudflare Pages Direct Upload:** This project requires server-side yt-dlp and FFmpeg. Uploading these source files to a static web host will display only a broken interface.

## Limitations and privacy

- Allowed input: public SoundCloud track or playlist URLs, including on.soundcloud.com share links. Only download recordings you own or are explicitly permitted to save, and respect SoundCloud's terms and content rights.
- No SoundCloud cookies, credentials, browser integration or DRM bypass. The source must be accessible from the Render server without signing in. Some tracks or all tracks may fail if SoundCloud blocks the data-centre IP or changes its API.
- The server uses a recent `yt-dlp` and FFmpeg to extract supported full-length audio, convert to MP3, and try to embed tags and artwork. Metadata/cover completeness depends on the source. It never knowingly labels a 30-second preview as a full recording.
- Source quality is shown as reported codec/bitrate when available and distinct from the MP3 output bitrate. 320 kbps MP3 output **cannot increase source fidelity**.
- 8 input links per click, 25 tracks per playlist, 2 hours / 120 MB per track, 350 MB max per playlist, and one processing job at a time on the free host. Browser download location is controlled by the browser: singles are direct MP3 downloads; playlists are ZIPs that preserve folders.
- Audio files are held temporarily on server disk and removed about 45 minutes after completion (or earlier when clearing finished jobs). No persistent database. Active jobs can be interrupted by free service restarts.
- Sessions use an HttpOnly same-site cookie, files are isolated per session and are not enumerated publicly. The server processes only allowlisted SoundCloud URLs, to avoid becoming an arbitrary URL fetch/proxy service.

## Run locally for development

Either install yt-dlp and ffmpeg in your PATH or run the Docker container:

```bash
docker build -t cloudseed-web .
docker run --rm -p 10000:10000 cloudseed-web
```

Then visit http://localhost:10000. No real downloads can happen until a working yt-dlp is installed.

The website and API also run with `python app.py` (Python 3.10+) and can be tested with `python -m unittest discover -s tests -v` without external dependencies. 

## Differences from the old Chrome extension prototype

- **No extension / no "Add to Chrome" text** anywhere in the website.
- Server-side audio processing allows supported non-MP3 source formats to be exported as MP3.
- Unlike an extension, the site cannot force a specific folder in users' Downloads. Playlists are packaged into ZIPs with folders instead.
- No SoundCloud inline buttons and no downloads while the website is closed on free hosting are guaranteed. Backend jobs may continue temporarily, but users should leave the page open until ready.
- Spotify and protected media are not yet implemented. Do not represent these as working.
