FROM docker:29-cli AS cli
FROM python:3.12-slim
COPY --from=cli /usr/local/bin/docker /usr/local/bin/docker
RUN pip install --no-cache-dir requests==2.32.5
WORKDIR /app
COPY paranoai /app/paranoai
ENTRYPOINT ["python","-u","-m","paranoai.server"]
