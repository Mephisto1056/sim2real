FROM ubuntu:22.04

ENV DEBIAN_FRONTEND=noninteractive \
    PYTHONUNBUFFERED=1 \
    BLENDER_BIN=/usr/local/blender/blender

RUN apt-get update && apt-get install -y --no-install-recommends \
    python3.11 python3.11-venv python3-pip \
    curl xz-utils libxi6 libxxf86vm1 libxfixes3 libxrender1 libgl1 libglu1-mesa \
    libegl1 libsm6 libxext6 && \
    rm -rf /var/lib/apt/lists/*

# 安装无头 Blender 4.2 LTS（Linux x86_64 生产批处理容器）
ARG BLENDER_VERSION=4.2.3
RUN curl -fsSL "https://download.blender.org/release/Blender4.2/blender-${BLENDER_VERSION}-linux-x64.tar.xz" -o /tmp/blender.tar.xz && \
    mkdir -p /usr/local/blender && \
    tar -xf /tmp/blender.tar.xz -C /usr/local/blender --strip-components=1 && \
    rm -f /tmp/blender.tar.xz

WORKDIR /app
COPY pyproject.toml README.md alembic.ini ./
COPY migrations ./migrations
COPY configs ./configs
COPY schemas ./schemas
COPY scripts ./scripts
COPY src ./src

RUN python3.11 -m pip install --no-cache-dir --upgrade pip && \
    python3.11 -m pip install --no-cache-dir -e .

EXPOSE 8000
CMD ["simdeliver", "serve", "--host", "0.0.0.0", "--port", "8000"]
