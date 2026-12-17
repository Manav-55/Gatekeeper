FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1 PIP_DISABLE_PIP_VERSION_CHECK=1
WORKDIR /app

COPY pyproject.toml ./
COPY src ./src
RUN pip install .

# config/ is bind-mounted by docker compose; baked-in copy is added by deployment images.
RUN useradd --system --uid 10001 gatekeeper
USER gatekeeper

EXPOSE 8080
# One worker by default: circuit-breaker state and the API-key cache are per process.
CMD ["sh", "-c", "exec uvicorn gatekeeper.main:create_app --factory --host 0.0.0.0 --port 8080 --workers ${GK_WORKERS:-1}"]
