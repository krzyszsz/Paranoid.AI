FROM docker:29.10.2-cli AS cli
FROM node:26-alpine AS ui
WORKDIR /src/frontend
COPY frontend/package*.json ./
RUN npm ci --no-fund --no-audit
COPY frontend ./
RUN npm test && npm run build

FROM python:3.15.3-slim
COPY --from=cli /usr/local/bin/docker /usr/local/bin/docker
RUN pip install --no-cache-dir requests==2.34.2 wsproto==1.3.2 h11==0.16.0
WORKDIR /app
COPY feedback_agent/__init__.py feedback_agent/config.py feedback_agent/skills.py feedback_agent/skills.json /app/feedback_agent/
COPY paranoid_ai /app/paranoid_ai
COPY --from=ui /src/paranoid_ai/web/app.js /app/paranoid_ai/web/
COPY docs/index.html docs/player.css docs/demo.mp4 docs/demo.webm docs/preview.png docs/demo.vtt /app/docs/
ENTRYPOINT ["python","-u","-m","paranoid_ai.server"]
