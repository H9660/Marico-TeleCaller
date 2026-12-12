FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1

WORKDIR /srv

# Layers run top to bottom and Docker reuses every layer until the first one whose input
# changed. So what changes rarely comes first (the dependency list and the install, which
# is slow) and what changes often comes last (the source code, a copy that takes a second).
COPY pyproject.toml ./

# Install the dependencies from pyproject.toml alone, without the source: editing code then
# never reinstalls them. The voice extra (Pipecat WebRTC) is Linux-only; the image always has
# it (ADR-017).
RUN python -c "import tomllib; p = tomllib.load(open('pyproject.toml', 'rb'))['project']; print('\n'.join(p['dependencies'] + p['optional-dependencies']['voice']))" > /tmp/requirements.txt \
    && pip install -r /tmp/requirements.txt \
    && rm /tmp/requirements.txt

# The application runs from /srv/backend, where `app` is importable, so it is not installed
# as a package.
COPY backend ./backend

WORKDIR /srv/backend
EXPOSE 8000

# Apply migrations, then serve. Single process: this is a modular monolith (ADR-010).
CMD ["sh", "-c", "alembic upgrade head && uvicorn app.asgi:app --host 0.0.0.0 --port 8000"]
