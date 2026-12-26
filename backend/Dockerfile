FROM python:3.14-slim AS dependencies
WORKDIR /app
ARG PIP_INDEX_URL=https://mirrors.aliyun.com/pypi/simple/
RUN pip install --disable-pip-version-check --no-cache-dir uv==0.13.6
COPY pyproject.toml uv.lock ./
# 保留 uv.lock 的版本和哈希，构建时可通过 PIP_INDEX_URL 切换下载源。
RUN uv export --locked --no-dev --no-emit-project -o requirements.txt > /dev/null \
    && uv venv \
    && uv pip sync --require-hashes --no-cache --default-index "$PIP_INDEX_URL" requirements.txt

FROM python:3.14-slim
WORKDIR /app
ENV PATH="/app/.venv/bin:$PATH" \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1
RUN apt-get update && apt-get install -y --no-install-recommends ffmpeg && rm -rf /var/lib/apt/lists/*
RUN useradd --system --no-create-home --user-group dt46 \
    && install -d -m 0700 -o dt46 -g dt46 /app/data
COPY --from=dependencies /app/.venv ./.venv
COPY app/ ./app/
USER dt46
CMD ["uvicorn", "app.main:create_app", "--factory", "--host", "0.0.0.0", "--port", "8000"]
