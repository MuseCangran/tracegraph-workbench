FROM node:22.22.0-bookworm-slim AS frontend
WORKDIR /app/web
COPY web/package.json web/package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY web/ ./
RUN npm run build

FROM python:3.12.7-slim-bookworm
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /app
RUN apt-get update && apt-get install -y --no-install-recommends libreoffice-impress tesseract-ocr fonts-dejavu-core && rm -rf /var/lib/apt/lists/*
COPY packages/ ./packages/
COPY workbench/requirements.lock workbench/enterprise-requirements.lock workbench/media-requirements.lock ./workbench/
RUN pip install --no-cache-dir -r workbench/requirements.lock && \
    pip install --no-cache-dir --require-hashes -r workbench/enterprise-requirements.lock && \
    pip install --no-cache-dir --require-hashes -r workbench/media-requirements.lock && pip check
COPY . .
COPY --from=frontend /app/web/dist/client ./web/dist/client
RUN useradd --uid 1000 --create-home app && mkdir -p workbench-data && chown app:app workbench-data
USER app
EXPOSE 8010
CMD ["python", "-m", "uvicorn", "workbench.app:app", "--host", "0.0.0.0", "--port", "8010"]
