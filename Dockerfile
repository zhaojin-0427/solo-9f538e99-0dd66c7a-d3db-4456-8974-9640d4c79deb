FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    MOSAIC_DB=/data/mosaic.db

WORKDIR /app

# 先装依赖，利用层缓存
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY app ./app
COPY wsgi.py .

# 数据卷目录，由非 root 用户持有
RUN mkdir -p /data && useradd -r -u 10001 appuser \
    && chown -R appuser:appuser /data /app
USER appuser

VOLUME ["/data"]
EXPOSE 8000

# 单 worker + 多线程：SQLite 单库写串行化由 BEGIN IMMEDIATE 保证，
# 避免多 worker 各自持有连接导致写锁竞争
CMD ["gunicorn", "--bind", "0.0.0.0:8000", "--workers", "1", \
     "--threads", "8", "--timeout", "60", "wsgi:app"]
