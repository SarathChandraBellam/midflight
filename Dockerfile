FROM python:3.12-slim

COPY --from=ghcr.io/astral-sh/uv:0.11 /uv /uvx /bin/

ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    PLAYWRIGHT_BROWSERS_PATH=/ms-playwright \
    MIDFLIGHT_HOST=0.0.0.0 \
    OMP_THREAD_LIMIT=1 \
    MIDFLIGHT_PORT=8000

WORKDIR /app
COPY pyproject.toml uv.lock README.md ./
COPY src ./src
COPY server.py ./

# WITH_BROWSER=1 adds the browse task and Chromium; it needs about 1 GB of memory.
# WITH_DOCUMENTS=1 adds extract_financials and the Tesseract OCR engine.
ARG WITH_BROWSER=1
ARG WITH_DOCUMENTS=1
RUN if [ "$WITH_DOCUMENTS" = "1" ]; then \
      apt-get update && apt-get install -y --no-install-recommends tesseract-ocr \
      && rm -rf /var/lib/apt/lists/*; \
    fi
RUN extras=""; \
    if [ "$WITH_BROWSER" = "1" ]; then extras="$extras --extra browser"; fi; \
    if [ "$WITH_DOCUMENTS" = "1" ]; then extras="$extras --extra documents"; fi; \
    uv sync --locked --no-dev $extras \
    && if [ "$WITH_BROWSER" = "1" ]; then uv run --no-sync playwright install --with-deps chromium; fi

RUN useradd --create-home --uid 10001 midflight && chown -R midflight /app
USER midflight

EXPOSE 8000
CMD ["uv", "run", "--no-sync", "server.py"]
