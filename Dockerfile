FROM python:3.12-slim-bookworm
ENV PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1 PLAYWRIGHT_BROWSERS_PATH=/opt/playwright DATA_DIR=/app/data PORT=10000 OMP_NUM_THREADS=1
WORKDIR /app
COPY requirements.txt .
RUN apt-get update && apt-get install -y --no-install-recommends libcairo2 libffi8 libatomic1 && rm -rf /var/lib/apt/lists/* \
    && pip install -r requirements.txt \
    && python -m playwright install --with-deps chromium
RUN useradd -m -u 10001 logoflow && mkdir -p /app/data && chown -R logoflow:logoflow /app /opt/playwright
COPY --chown=logoflow:logoflow . /app/
# Fail the build if a partial source upload is missing a required entry point.
RUN test -f /app/compose.py && test -f /app/claude_import.py && test -f /app/engine_hotfix.py && test -f /app/static/index.html
USER logoflow
# Smoke-test imports without production secrets, only during image build.
RUN ALLOW_LOCAL_DEV=true ADMIN_PASSWORD='' DATA_DIR=/tmp/logoflow-build-smoke python -c 'import app; assert app.app is not None'
EXPOSE 10000
CMD ["sh","-c","uvicorn app:app --host 0.0.0.0 --port ${PORT:-10000} --workers 1 --no-access-log"]
