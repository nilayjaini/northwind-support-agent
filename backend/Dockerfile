# Backend image for Render / Fly / Cloud Run.
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1

WORKDIR /app

# Dependencies first so code edits don't bust the layer cache.
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY app ./app
COPY kb ./kb

# Render/Cloud Run inject $PORT; default to 8000 for local `docker run`.
ENV PORT=8000
EXPOSE 8000

# Single worker on purpose: session memory and the in-memory vector index are
# process-local. Scaling out needs Redis/pgvector first — see README.
CMD ["sh", "-c", "uvicorn app.main:app --host 0.0.0.0 --port ${PORT} --workers 1"]
