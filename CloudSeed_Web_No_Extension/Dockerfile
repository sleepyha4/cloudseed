FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PORT=10000
RUN apt-get update \
    && apt-get install -y --no-install-recommends ffmpeg ca-certificates \
    && rm -rf /var/lib/apt/lists/* \
    && python -m pip install --no-cache-dir --upgrade yt-dlp
WORKDIR /app
COPY app.py downloader.py ./
COPY static ./static
RUN useradd --uid 10001 --create-home cloudseed \
    && mkdir -p /tmp/cloudseed_web_jobs \
    && chown -R cloudseed:cloudseed /tmp/cloudseed_web_jobs /app
USER cloudseed
EXPOSE 10000
CMD ["python", "app.py"]
