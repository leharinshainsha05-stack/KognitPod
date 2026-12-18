FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /srv

COPY requirements.txt .
RUN grep -v '^#' requirements.txt | grep -v '^pytest' > /tmp/req.txt && pip install --no-cache-dir -r /tmp/req.txt

COPY app ./app

# SQLite + uploaded files live here: mount a persistent disk/volume on /data
ENV KP_DATA_DIR=/data KP_DATABASE_URL=sqlite:////data/kognitpod.db
VOLUME /data

EXPOSE 8000
CMD ["sh", "-c", "uvicorn app.main:app --host 0.0.0.0 --port ${PORT:-8000}"]
