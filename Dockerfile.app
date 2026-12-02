# CareerSignal Streamlit app. Build from the project root: docker build -f Dockerfile.app -t careersignal-app .
FROM python:3.11-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1

WORKDIR /app
COPY app/requirements.lock .
RUN pip install -r requirements.lock

COPY app ./app
RUN chmod -R a+rX /app

# run as a non-root user
RUN useradd --create-home --uid 10001 app
USER app
WORKDIR /app/app

EXPOSE 8501
# Streamlit's own liveness endpoint
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
  CMD python -c "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://localhost:8501/_stcore/health').read()==b'ok' else 1)"

CMD ["streamlit", "run", "streamlit_app.py", "--server.port=8501", "--server.address=0.0.0.0"]
