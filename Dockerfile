# tylo-remote server: one container, plain HTTP on port 8780. TLS is the job of your front door.
FROM python:3.13-slim

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1 PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /app
# Dependencies first so code edits don't reinstall them.
COPY pyproject.toml README.md ./
RUN python - <<'PY' > /tmp/requirements.txt
import tomllib
print("\n".join(tomllib.load(open("pyproject.toml", "rb"))["project"]["dependencies"]))
PY
RUN pip install -r /tmp/requirements.txt

COPY python ./python
COPY web ./web
RUN pip install --no-deps . && mkdir -p /data && chown 10001:10001 /data

ENV TYLO_WEB=/app/web TYLO_DATA=/data TYLO_LISTEN=0.0.0.0:8780
# compose.yaml runs this as the owner of the host's data directory, so you can edit its files.
USER 10001:10001
VOLUME /data
EXPOSE 8780
HEALTHCHECK --interval=30s --timeout=5s CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8780/healthz', timeout=4)"
CMD ["tylo-server"]
