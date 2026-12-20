FROM ghcr.io/astral-sh/uv:0.13.10 AS uv
FROM python:3.13-slim

COPY --from=uv /uv /usr/local/bin/uv
ENV UV_PYTHON_DOWNLOADS=never UV_LINK_MODE=copy
WORKDIR /app

COPY pyproject.toml uv.lock .python-version ./
RUN uv sync --locked --no-dev \
    && useradd --system --no-create-home app \
    && install -d -o app -g app /data

COPY src ./src
USER app
ENV PATH="/app/.venv/bin:$PATH"

ENTRYPOINT ["uvicorn", "--host", "0.0.0.0", "--port", "8000"]
CMD ["src.gateway:app"]
