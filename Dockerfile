FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    UV_SYSTEM_PYTHON=1 \
    UV_LINK_MODE=copy

RUN pip install --no-cache-dir uv==0.5.11

WORKDIR /app
COPY pyproject.toml ./
RUN uv pip install --system .

COPY src/ ./src/
RUN uv pip install --system .

EXPOSE 8080

CMD ["python", "-m", "strava_mcp.main"]
