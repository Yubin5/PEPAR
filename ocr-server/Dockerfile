FROM python:3.11-slim
WORKDIR /app
RUN apt-get update && apt-get install -y --no-install-recommends \
        libgomp1 libglib2.0-0 libgl1 \
    && rm -rf /var/lib/apt/lists/*
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY server.py .
RUN useradd -r -m ocr && mkdir -p /models && chown -R ocr /app /models
USER ocr
ENV OCR_HOST=127.0.0.1 OCR_PORT=8780 OCR_MODEL_TYPE=mobile OCR_MODEL_DIR=/models PYTHONUNBUFFERED=1
HEALTHCHECK --interval=30s --timeout=5s --start-period=15s \
  CMD python -c "import os, urllib.request; urllib.request.urlopen(f'http://127.0.0.1:{os.environ.get(\"OCR_PORT\", \"8780\")}/health', timeout=3)"
CMD ["python", "server.py"]
