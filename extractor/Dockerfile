# Built from the repository root; .dockerignore lets in only the files copied here.
FROM python:3.13-slim
COPY --from=ghcr.io/astral-sh/uv:0.14.0 /uv /bin/uv
WORKDIR /srv
COPY pyproject.toml uv.lock ./
COPY src src
ENV UV_COMPILE_BYTECODE=1
RUN uv sync --locked --no-dev --no-editable
USER nobody
ENV HOST=0.0.0.0
EXPOSE 8080
CMD ["/srv/.venv/bin/python", "-m", "wia.server"]
