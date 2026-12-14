FROM node:24.21.0-alpine3.24 AS web
WORKDIR /web
COPY web/package*.json ./
RUN npm ci --no-audit --no-fund
COPY web/ ./
RUN npm run build

FROM python:3.13-slim-bookworm
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
WORKDIR /service
COPY requirements.lock ./
RUN pip install --no-cache-dir -r requirements.lock && useradd -u 1000 -M hub && install -d -m 700 -o hub /data /keys
COPY --from=web /web/dist static/
COPY app/ app/
USER hub
HEALTHCHECK --interval=30s --start-period=10s --timeout=5s CMD ["python","-c","import urllib.request; urllib.request.urlopen('http://127.0.0.1:8787/health')"]
CMD ["uvicorn","app.main:app","--host","0.0.0.0","--port","8787","--no-access-log","--no-proxy-headers"]
