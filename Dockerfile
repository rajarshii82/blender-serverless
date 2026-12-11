
FROM nvidia/cuda:12.4.1-runtime-ubuntu22.04

ENV DEBIAN_FRONTEND=noninteractive
ENV NVIDIA_DRIVER_CAPABILITIES=all

RUN apt-get update && apt-get install -y \
    python3 \
    python3-pip \
    wget \
    xz-utils \
    ffmpeg \
    libgl1 \
    libegl1 \
    libx11-6 \
    libxi6 \
    libxxf86vm1 \
    libxrender1 \
    libxfixes3 \
    libxkbcommon0 \
    libsm6 \
    && rm -rf /var/lib/apt/lists/*

RUN wget -q \
    https://download.blender.org/release/Blender4.5/blender-4.5.0-linux-x64.tar.xz \
    -O /tmp/blender.tar.xz \
    && mkdir -p /opt/blender \
    && tar -xf /tmp/blender.tar.xz \
       -C /opt/blender --strip-components=1 \
    && rm /tmp/blender.tar.xz

ENV PATH="/opt/blender:${PATH}"

WORKDIR /app

COPY requirements.txt .
RUN pip3 install --no-cache-dir -r requirements.txt

COPY handler.py .
COPY test_scene.py .
COPY scenes/ scenes/

CMD ["python3", "-u", "handler.py"]
