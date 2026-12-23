FROM python:3.15.3-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    AGENT_IN_CONTAINER=1 \
    PLAYWRIGHT_BROWSERS_PATH=/ms-playwright

RUN set -eux; \
    apt-get update; \
    apt-get install -y --no-install-recommends ca-certificates; \
    sed -i 's|http://deb.debian.org/debian|https://deb.debian.org/debian|g; s|http://security.debian.org/debian-security|https://security.debian.org/debian-security|g' /etc/apt/sources.list /etc/apt/sources.list.d/*.sources 2>/dev/null || true; \
    apt-get update; \
    apt-get install -y --no-install-recommends chromium curl git jq; \
    rm -rf /var/lib/apt/lists/*

RUN python -m pip install --no-cache-dir \
    beautifulsoup4==4.15.0 \
    playwright==1.66.1 \
    pytest==9.2.0 \
    requests==2.34.2

RUN set -eux; \
    python -m playwright install chromium; \
    chmod -R a+rX /ms-playwright

# The integration suite starts a controller in this image.
RUN pip install --no-cache-dir wsproto==1.3.2 h11==0.16.0
WORKDIR /app
COPY feedback_agent /app/feedback_agent

ENTRYPOINT ["python", "-m", "feedback_agent.cli"]
