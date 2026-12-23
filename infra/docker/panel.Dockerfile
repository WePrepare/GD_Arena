# syntax=docker/dockerfile:1
# The LiveKit panel worker (and the synthetic room, which needs the LiveKit SDK).
# It has newer library versions than the API, so it is a separate image.
FROM python:3.12-slim
RUN apt-get update && apt-get install -y --no-install-recommends git ca-certificates \
    && rm -rf /var/lib/apt/lists/*
WORKDIR /app
COPY services/requirements*.txt services/
RUN --mount=type=secret,id=github_token \
    if [ -s /run/secrets/github_token ]; then \
      export GIT_CONFIG_COUNT=1 \
        GIT_CONFIG_KEY_0="url.https://x-access-token:$(cat /run/secrets/github_token)@github.com/.insteadOf" \
        GIT_CONFIG_VALUE_0="https://github.com/"; \
    fi; \
    pip install --no-cache-dir -r services/requirements-panel.txt anthropic==0.42.0
COPY services services
RUN useradd --system --uid 10001 --create-home app && mkdir -p services/media && chown app services/media
USER app
ENV PYTHONUNBUFFERED=1
CMD ["python", "-m", "services.panel_worker", "start"]
