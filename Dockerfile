FROM python:3.12-slim@sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1

WORKDIR /app
COPY pyproject.toml README.md ./
COPY src ./src
RUN pip install '.[web]'

# Data never lives in the image: it comes from the volume mounted on /data
# (the folder must exist on the host and be writable by the user the container runs as).
ENV PERSONAL_FINANCE_DATA=/data
RUN useradd --uid 1000 --no-create-home --shell /usr/sbin/nologin app
USER 1000:1000

EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
  CMD ["python", "-c", "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8000/healthz', timeout=3).status == 200 else 1)"]

# No access log (it would record paths and query strings, later OAuth codes) and no
# server banner. Proxy headers are trusted only from FORWARDED_ALLOW_IPS (set in compose).
CMD ["uvicorn", "personal_finance.web.app:app", "--host", "0.0.0.0", "--port", "8000", \
     "--proxy-headers", "--no-access-log", "--no-server-header"]
