# ServiceKB-RAG 镜像：FastAPI + SQLite + 本地 fastembed 向量模型，CPU 即可运行
FROM python:3.11-slim

ARG PIP_INDEX_URL=https://mirrors.aliyun.com/pypi/simple
ENV PIP_INDEX_URL=${PIP_INDEX_URL} \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONIOENCODING=utf-8 \
    KB_DATA_DIR=/app/data \
    FASTEMBED_CACHE_PATH=/app/models \
    HF_ENDPOINT=https://hf-mirror.com

WORKDIR /app

# 先装依赖，代码改动时可以复用这一层缓存
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY app ./app
COPY web ./web
COPY scripts ./scripts
COPY 语料 ./语料
COPY eval ./eval

# 前端依赖打进镜像，页面不再依赖 CDN；下载失败时页面会自动回退到 CDN，不影响构建
RUN python scripts/fetch_vendor.py || echo "vendor 下载失败，运行时走 CDN"

EXPOSE 8002
# 首次启动（data 卷里没有用户）会自动初始化组织架构并导入 39 篇语料
CMD ["python", "scripts/start.py", "--host", "0.0.0.0", "--port", "8002", "--no-browser"]
