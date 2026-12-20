FROM python:3.11-slim

WORKDIR /srv
# fonts-noto-cjk：PDF 中文字形；libpango/libpangocairo/libgdk-pixbuf/libharfbuzz：
# WeasyPrint 的运行时依赖，缺任何一个都会在导入时报 "cannot load library libgobject-2.0-0"，
# 届时后端自动降级到 matplotlib 纯文本排版（能用，但没有表格/分页美观度）。
RUN sed -i "s/security.debian.org/mirrors.aliyun.com/g" /etc/apt/sources.list.d/debian.sources
RUN sed -i "s/deb.debian.org/mirrors.aliyun.com/g" /etc/apt/sources.list.d/debian.sources
RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        fonts-noto-cjk \
        libpango-1.0-0 \
        libpangocairo-1.0-0 \
        libgdk-pixbuf-2.0-0 \
        libharfbuzz0b \
        libffi-dev \
        shared-mime-info \
    && rm -rf /var/lib/apt/lists/*
COPY requirements.txt .
RUN pip install --no-cache-dir --retries 5 -i https://pypi.tuna.tsinghua.edu.cn/simple -r requirements.txt

COPY app ./app

EXPOSE 8000
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]