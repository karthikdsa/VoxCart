FROM python:3.12-slim
COPY --from=ghcr.io/astral-sh/uv:0.13.15 /uv /usr/local/bin/uv
WORKDIR /app
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project && useradd --create-home app
COPY app.py ./
COPY voxcart/ voxcart/
COPY migrations/ migrations/
COPY config/ config/
COPY policies/ policies/
COPY .streamlit/config.toml .streamlit/config.toml
USER app
EXPOSE 8501
CMD ["/app/.venv/bin/streamlit","run","app.py","--server.address=0.0.0.0","--server.headless=true","--browser.gatherUsageStats=false"]

