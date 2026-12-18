FROM python:3.12-slim
ENV PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1 TZ=Asia/Dhaka MARS_DATA_DIR=/data
RUN apt-get update && apt-get install -y --no-install-recommends ffmpeg ca-certificates tzdata fonts-dejavu-core && rm -rf /var/lib/apt/lists/*
WORKDIR /app
COPY requirements-full.txt .
RUN pip install --no-cache-dir -r requirements-full.txt
COPY . .
RUN chmod +x entrypoint.sh && mkdir -p /data
# Polling bot: no HTTP port needed. Do not add a public port in Northflank.
ENTRYPOINT ["./entrypoint.sh"]
CMD ["python","main.py"]
