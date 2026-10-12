FROM python:3.12.7-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONPATH=/app/src \
    PIP_NO_CACHE_DIR=1

WORKDIR /app

RUN groupadd --gid 10001 appgroup \
    && useradd --uid 10001 --gid appgroup --shell /usr/sbin/nologin --create-home appuser \
    && mkdir -p /data/uploads \
    && chown -R appuser:appgroup /app /data/uploads

COPY pyproject.toml alembic.ini ./
COPY src ./src
COPY migrations ./migrations
COPY prompts ./prompts
COPY protocols ./protocols
COPY scripts ./scripts

RUN pip install --upgrade pip \
    && pip install .

USER appuser

EXPOSE 8000 8001

CMD ["uvicorn", "api.app:create_app", "--factory", "--host", "0.0.0.0", "--port", "8000"]
