FROM python:3.11-slim-bookworm

WORKDIR /srv
# fonts-noto-cjk：PDF 与 matplotlib 图中文字形（缺它 3D 曲面的中文标题会渲染成方框）；
# fontconfig：提供 fc-cache/fc-list，字体装完必须刷新缓存，否则 matplotlib 与 VTK 都扫不到；
# libfreetype6：matplotlib 写 PNG 的字体光栅化后端（Agg 依赖）；
# libpango/libpangocairo/libgdk-pixbuf/libharfbuzz：
# WeasyPrint 的运行时依赖，缺任何一个都会在导入时报 "cannot load library libgobject-2.0-0"，
# 届时后端自动降级到 matplotlib 纯文本排版（能用，但没有表格/分页美观度）。
# libgl1/libglib2.0-0/libxrender1/libxext6：pyvista/VTK 的离屏渲染依赖（SURFACE3D_ENGINE=pyvista
# 时才真正用到）。缺 libgl1 的表现很阴间：import pyvista 成功、建渲染窗口才炸，
# 所以这里一次性装齐，让 /health 的 pyvista_window_ok 有机会是真的。
RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        fonts-noto-cjk \
        fontconfig \
        libfreetype6 \
        libpango-1.0-0 \
        libpangocairo-1.0-0 \
        libgdk-pixbuf-2.0-0 \
        libharfbuzz0b \
        libffi-dev \
        libgl1 \
        libglib2.0-0 \
        libxrender1 \
        libxext6 \
        shared-mime-info \
    && rm -rf /var/lib/apt/lists/*

# 中文渲染的构建期硬闸门（对应修复报告 §8 的「四连验证」第 ① 条）：
# 字体装没装、fontconfig 认不认，必须在 docker build 阶段就炸掉，
# 而不是让用户在页面上收到一张全是豆腐块的图——那种失败在日志里没有任何异常。
# test -s 判的是「fc-list :lang=zh 有输出」，所以换字体族（文泉驿/思源）也不用改 Dockerfile。
RUN fc-cache -f \
    && fc-list :lang=zh | tee /tmp/zh-fonts.log \
    && test -s /tmp/zh-fonts.log || { echo "BUILD FAILED: 镜像里没有任何中文字体"; exit 1; }

COPY requirements.txt .
RUN pip install --no-cache-dir --retries 5 -i https://pypi.tuna.tsinghua.edu.cn/simple -r requirements.txt

# matplotlib 的字体清单是**带缓存**的：只要 fontList 缓存早于 apt 装字体生成（本机装过新字体、
# 或镜像分层顺序变动），matplotlib 就永远扫不到 Noto CJK——fc-list 有输出、构建闸门也过了，
# 图里的中文照样整片口口口，日志零异常。所以 pip 之后必须清缓存。
RUN rm -rf /root/.cache/matplotlib \
    && python -c "import matplotlib as m; import shutil; shutil.rmtree(m.get_cachedir(), ignore_errors=True)"

COPY app ./app

# 构建期用 matplotlib 自己的字形表实测一次（get_char_index 回 0 就是没字形），
# 比 fc-list 更接近真相：族名解析落到 DejaVu 时 fc-list 一样有输出，但图里全是方块。
# 这一步炸掉镜像就建不出来，用户不会在页面上收到一张豆腐块图。
RUN python -m app.font_gate

# 容器默认是 POSIX locale：VTK 与 matplotlib 拿到的族名会被截成 ASCII，中文族名匹配不上。
# PYVISTA_OFF_SCREEN 是全局离屏开关（代码里也显式设了一次，双保险，绝不弹窗）。
ENV LANG=C.UTF-8 \
    LC_ALL=C.UTF-8 \
    PYTHONIOENCODING=utf-8 \
    PYVISTA_OFF_SCREEN=true

EXPOSE 8000
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]