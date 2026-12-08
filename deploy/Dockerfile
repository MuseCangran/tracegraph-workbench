FROM node:22.22.0-bookworm-slim AS web-development
WORKDIR /app/web
COPY web/package.json web/package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY web/ ./
CMD ["npm", "run", "dev"]

FROM web-development AS web-build
RUN npm run build

FROM python:3.12.7-slim-bookworm AS python-base
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 UV_NO_CACHE=1
RUN pip install --no-cache-dir uv==0.13.13

FROM python-base AS evaluation
WORKDIR /app
COPY workbench/evaluation/ragas-requirements.lock ./
RUN uv venv /opt/ragas && \
    uv pip install --python /opt/ragas/bin/python --require-hashes -r ragas-requirements.lock && \
    uv pip check --python /opt/ragas/bin/python

FROM python-base AS application
ENV WORKBENCH_RAGAS_PYTHON=/opt/ragas/bin/python RAGAS_DO_NOT_TRACK=true
WORKDIR /app
RUN apt-get update && apt-get install -y --no-install-recommends \
        libreoffice-impress tesseract-ocr tesseract-ocr-chi-sim fonts-dejavu-core fonts-noto-cjk \
    && rm -rf /var/lib/apt/lists/*
COPY packages/ ./packages/
COPY workbench/requirements.lock workbench/enterprise-requirements.lock workbench/media-requirements.lock ./workbench/
RUN uv pip install --system -r workbench/requirements.lock && \
    uv pip install --system --require-hashes -r workbench/enterprise-requirements.lock && \
    uv pip install --system --require-hashes -r workbench/media-requirements.lock && \
    uv pip check --system
COPY --from=evaluation /opt/ragas /opt/ragas
COPY . .
COPY --from=web-build /app/web/dist/client ./web/dist/client
RUN useradd --uid 1000 --create-home app && mkdir -p workbench-data && chown app:app workbench-data
USER app
EXPOSE 8010
CMD ["python", "-m", "uvicorn", "workbench.app:app", "--host", "0.0.0.0", "--port", "8010"]
