FROM python:3.12-slim

WORKDIR /app
ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHON_DOTENV_DISABLED=1 \
    PROCUREMENT_DEMO_DIR=/demo-data

COPY requirements.txt requirements.lock ./
RUN python -m pip install --disable-pip-version-check --no-cache-dir --only-binary=:all: \
        -r requirements.txt -r requirements.lock \
    && python -m pip check \
    && mkdir -p /demo-data /app/runtime \
    && chown 10001:10001 /demo-data /app/runtime

COPY backend/ ./backend/
COPY frontend/ ./frontend/
COPY scripts/ ./scripts/
COPY server.py manage.py ./
USER 10001:10001

EXPOSE 8010
HEALTHCHECK --interval=15s --timeout=5s --start-period=45s --retries=3 \
    CMD ["python", "-c", "from urllib.request import urlopen; urlopen('http://127.0.0.1:8010/api/health', timeout=3).close()"]
CMD ["sh", "-ec", "python manage.py init-demo && exec python server.py --demo --host 0.0.0.0 --port 8010"]
