FROM docker:29-cli AS cli
FROM node:22-alpine AS ui
WORKDIR /src/frontend
COPY frontend/package*.json ./
RUN npm ci --no-fund --no-audit
COPY frontend ./
RUN npm test && npm run build

FROM python:3.12-slim
COPY --from=cli /usr/local/bin/docker /usr/local/bin/docker
RUN pip install --no-cache-dir requests==2.32.5 wsproto==1.2.0 h11==0.16.0
WORKDIR /app
COPY paranoid_ai /app/paranoid_ai
COPY --from=ui /src/paranoid_ai/web/app.js /app/paranoid_ai/web/
COPY docs/index.html docs/player.css docs/demo.mp4 docs/demo.webm docs/preview.png docs/demo.vtt /app/docs/
ENTRYPOINT ["python","-u","-m","paranoid_ai.server"]
