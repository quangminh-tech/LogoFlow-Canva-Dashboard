FROM python:3.12-slim-bookworm
ENV PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1 PLAYWRIGHT_BROWSERS_PATH=/opt/playwright DATA_DIR=/app/data PORT=10000 OMP_NUM_THREADS=1
WORKDIR /app
COPY requirements.txt .
RUN apt-get update && apt-get install -y --no-install-recommends libcairo2 libffi8 libatomic1 && rm -rf /var/lib/apt/lists/* \
    && pip install -r requirements.txt \
    && python -m playwright install --with-deps chromium
RUN useradd -m -u 10001 logoflow && mkdir -p /app/data && chown -R logoflow:logoflow /app /opt/playwright
COPY --chown=logoflow:logoflow app.py engine.py engine_hotfix.py compose.py claude_import.py ./
COPY --chown=logoflow:logoflow static ./static
USER logoflow
EXPOSE 10000
CMD ["sh","-c","uvicorn app:app --host 0.0.0.0 --port ${PORT:-10000} --workers 1 --no-access-log"]
