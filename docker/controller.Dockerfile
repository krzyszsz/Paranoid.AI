FROM docker:29-cli AS cli
FROM node:22-alpine AS ui
WORKDIR /src/frontend
COPY frontend/package*.json ./
RUN npm ci --no-fund --no-audit
COPY frontend ./
RUN npm test && npm run build

FROM python:3.12-slim
COPY --from=cli /usr/local/bin/docker /usr/local/bin/docker
RUN pip install --no-cache-dir requests==2.32.5
WORKDIR /app
COPY paranoai /app/paranoai
COPY --from=ui /src/paranoai/web/app.js /app/paranoai/web/
COPY docs/index.html docs/player.css docs/demo.mp4 docs/demo.webm docs/preview.png docs/demo.vtt /app/docs/
ENTRYPOINT ["python","-u","-m","paranoai.server"]
