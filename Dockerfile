# CareerSignal scheduled refresh job (also the base for the app image later).
FROM python:3.11-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1 \
    DATA_DIR=/tmp/data

WORKDIR /app
COPY requirements.lock .
RUN pip install -r requirements.lock

COPY scripts ./scripts
RUN chmod -R a+rX /app

# run as a non-root user
RUN useradd --create-home --uid 10001 app && mkdir -p /tmp/data && chown -R app /tmp/data
USER app
WORKDIR /app/scripts

# batch job: healthy if the libraries the job needs can be imported
HEALTHCHECK --interval=60s --timeout=10s --retries=2 \
  CMD python -c "import pandas, sqlalchemy, pymysql, pyarrow" || exit 1

ENTRYPOINT ["python", "refresh.py"]
CMD ["daily"]
