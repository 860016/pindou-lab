# pindou-lab 1K拼豆图纸实验室 —— CloudBase 云托管（容器型）镜像
# 基础镜像选 slim，减少体积与攻击面；Python 3.11 与 requirements.txt 中的科学计算轮兼容
FROM python:3.11-slim

# 容器无需交互，关闭 Python 缓冲让日志实时输出；Docker 部署不启用飞牛一键登录
ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1 \
    PINDou_DEPLOY=docker

WORKDIR /app

# 先单独安装依赖，利用 Docker 层缓存（代码变动时不重装依赖）
COPY requirements.txt ./
RUN pip install --upgrade pip && pip install -r requirements.txt

# 复制运行时必需的应用代码与色卡数据
COPY app/ ./app/
COPY data/palettes/ ./data/palettes/

# 运行时生成目录（预览图 / 图纸 / 会话），容器可写
RUN mkdir -p /app/out

# 榜单页是随代码发布的静态产物（bench.py 生成后被 .dockerignore 排除），
# 这里单独拷进镜像，保证线上 /out/bench.html 可访问；首页顶栏入口指向它。
# bench_*.png 是榜单里的原图↔各档对照素材，一并拷入，否则线上全是裂图。
COPY out/bench.html /app/out/bench.html
COPY out/bench_*.png /app/out/

# CloudBase 云托管通过 PORT 注入监听端口；本地默认 8080
ENV PORT=8080
EXPOSE 8080

# 监听 0.0.0.0，端口取自平台注入的 PORT（容器型服务关键约束）
CMD ["sh", "-c", "uvicorn app.main:app --host 0.0.0.0 --port ${PORT}"]
