FROM python:3.12-slim

# ffmpeg transcodes the doorbell's AAC talk channel <-> PCM for the browser.
RUN apt-get update \
    && apt-get install -y --no-install-recommends ffmpeg \
    && rm -rf /var/lib/apt/lists/*
RUN pip install --no-cache-dir "aiohttp==3.9.5"

WORKDIR /app
COPY server.py /app/server.py
COPY www /app/www

CMD ["python", "-u", "server.py"]
