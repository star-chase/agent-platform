# 真正的多阶段构建：
# Stage 1 (frontend-builder): 用 Node 22 + pnpm 编译 React 19 + TS 前端工作台，
# 避免宿主机忘跑 pnpm build 导致镜像打包旧产物；Node 工具链绝不进入运行期镜像。
FROM node:22-slim AS frontend-builder

WORKDIR /build/frontend
RUN corepack enable
COPY frontend/package.json frontend/pnpm-lock.yaml frontend/pnpm-workspace.yaml ./
RUN pnpm install --frozen-lockfile
COPY frontend/ ./
RUN pnpm build

# Stage 2 (runtime): python:3.12-slim 而不是 alpine —— openai/psycopg 均有 manylinux wheel，且与 README/CI 版本一致。
FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1

WORKDIR /app

COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt

RUN useradd --create-home --shell /usr/sbin/nologin appuser

COPY --chown=appuser:appuser app/ ./app/
COPY --from=frontend-builder --chown=appuser:appuser /build/web/ ./web/

USER appuser

CMD ["python", "-m", "app.worker"]
