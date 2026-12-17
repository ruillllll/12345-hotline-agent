# 12345 热线政策助手后端镜像
FROM python:3.11-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1

WORKDIR /app

# 系统依赖（pdfplumber 需要部分 C 库，paddleocr 场景可另行扩展）
RUN apt-get update && apt-get install -y --no-install-recommends \
    build-essential \
    libjpeg62-turbo \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

ARG GOV12345_INSTALL_MILVUS=false
ARG GOV12345_INSTALL_LOCAL_EMBEDDINGS=false
RUN if [ "$GOV12345_INSTALL_MILVUS" = "true" ]; then pip install 'pymilvus>=2.6,<3'; fi \
    && if [ "$GOV12345_INSTALL_LOCAL_EMBEDDINGS" = "true" ]; then pip install 'sentence-transformers>=2.7'; fi

COPY app ./app
COPY scripts ./scripts

EXPOSE 8000

# 启动：等待依赖就绪后运行
CMD ["sh", "-c", "python -m scripts.wait_for_deps && uvicorn app.main:app --host 0.0.0.0 --port 8000"]
