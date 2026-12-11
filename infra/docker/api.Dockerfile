# syntax=docker/dockerfile:1
# The API, the realtime gateway and the background workers share this image.
# Build from the repository root. ai-core comes from a GitHub repository; if it is
# private: docker build --secret id=github_token,env=GITHUB_TOKEN ...
FROM python:3.12-slim
ARG REQUIREMENTS=services/requirements.txt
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
    pip install --no-cache-dir -r "$REQUIREMENTS" -r services/requirements-llm.txt
COPY alembic.ini ./
COPY services services
RUN useradd --system --uid 10001 --create-home app && mkdir -p services/media && chown app services/media
USER app
ENV PYTHONUNBUFFERED=1
EXPOSE 8000
CMD ["uvicorn", "services.main:app", "--host", "0.0.0.0", "--port", "8000", "--proxy-headers", "--forwarded-allow-ips", "*"]
