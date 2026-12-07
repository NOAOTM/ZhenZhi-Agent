FROM python:3.11-slim

WORKDIR /srv
# fonts-noto-cjk：PDF 与 matplotlib 图中文字形（缺它 3D 曲面的中文标题会渲染成方框）；
# libfreetype6：matplotlib 写 PNG 的字体光栅化后端（Agg 依赖）；
# libpango/libpangocairo/libgdk-pixbuf/libharfbuzz：
# WeasyPrint 的运行时依赖，缺任何一个都会在导入时报 "cannot load library libgobject-2.0-0"，
# 届时后端自动降级到 matplotlib 纯文本排版（能用，但没有表格/分页美观度）。
RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        fonts-noto-cjk \
        libfreetype6 \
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