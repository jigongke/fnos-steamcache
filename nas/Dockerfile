FROM docker.m.daocloud.io/library/debian:bookworm-slim
RUN sed -i 's/deb.debian.org/mirrors.ustc.edu.cn/g' /etc/apt/sources.list.d/debian.sources \
 && apt-get update \
 && apt-get install -y --no-install-recommends libssl3 ca-certificates iproute2 \
 && rm -rf /var/lib/apt/lists/*
