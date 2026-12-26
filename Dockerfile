FROM python:3.15-slim

# The MCP registry checks this label against server.json
LABEL io.modelcontextprotocol.server.name="io.github.spoisseroux/modellocker"
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 HF_HUB_DISABLE_TELEMETRY=1 HF_HOME=/tmp/hf
WORKDIR /app

COPY pyproject.toml requirements.lock /app/
COPY modellocker /app/modellocker
COPY tests /app/tests
COPY seed /app/seed
COPY tools /app/tools
RUN pip install --no-cache-dir -c requirements.lock ".[test,s3]"

# Runs as an unprivileged uid; compose sets it from PUID/PGID (must own the library folder).
# The two folders exist so a quick `docker run` without mounts starts too (its data then lives in anonymous volumes).
RUN mkdir -p /library /data && chown 1000:1000 /library /data
VOLUME ["/library", "/data"]
USER 1000:1000
EXPOSE 8080
HEALTHCHECK --interval=30s --timeout=5s --retries=3 CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8080/healthz', timeout=3).read()"]
ENTRYPOINT ["python", "-m", "modellocker"]
