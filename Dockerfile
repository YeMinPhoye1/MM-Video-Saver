FROM python:3.11-slim

ENV MALLOC_ARENA_MAX=2 \
    NODE_OPTIONS="--max-old-space-size=96"

RUN apt-get update && apt-get install -y ffmpeg curl unzip ca-certificates nodejs \
    && (apt-get install -y quickjs || true) \
    && rm -rf /var/lib/apt/lists/* \
    && WGCF_VER=$(curl -fsSLI -o /dev/null -w '%{url_effective}' https://github.com/ViRb3/wgcf/releases/latest | sed -n 's|.*/tag/v||p') \
    && WGCF_VER=${WGCF_VER:-2.2.22} \
    && curl -fsSL "https://github.com/ViRb3/wgcf/releases/download/v${WGCF_VER}/wgcf_${WGCF_VER}_linux_amd64" -o /usr/local/bin/wgcf \
    && chmod +x /usr/local/bin/wgcf \
    && mkdir -p /tmp/wp \
    && curl -fsSL https://github.com/pufferffish/wireproxy/releases/latest/download/wireproxy_linux_amd64.tar.gz | tar -xz -C /tmp/wp \
    && mv /tmp/wp/wireproxy /usr/local/bin/wireproxy \
    && chmod +x /usr/local/bin/wireproxy \
    && rm -rf /tmp/wp

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir --upgrade -r requirements.txt \
    && (pip install --no-cache-dir --only-binary=:all: cryptg || true)
COPY . .
CMD ["python", "bot.py"]
