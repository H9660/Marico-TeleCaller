FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1

WORKDIR /srv

COPY pyproject.toml ./
COPY backend ./backend
# The voice extra (Pipecat WebRTC) is Linux-only; the image always has it (ADR-017).
RUN pip install ".[voice]"

WORKDIR /srv/backend
EXPOSE 8000

# Apply migrations, then serve. Single process: this is a modular monolith (ADR-010).
CMD ["sh", "-c", "alembic upgrade head && uvicorn app.asgi:app --host 0.0.0.0 --port 8000"]
