FROM docker:29-cli AS docker
FROM python:3.13-slim
RUN apt-get update && apt-get install -y --no-install-recommends git ca-certificates && rm -rf /var/lib/apt/lists/*
COPY --from=docker /usr/local/bin/docker /usr/local/bin/docker
COPY --from=docker /usr/local/libexec/docker/cli-plugins /usr/local/libexec/docker/cli-plugins
WORKDIR /opt/deployz
COPY pyproject.toml README.md ./
COPY deployz ./deployz
RUN pip install --no-cache-dir .
ENV DEPLOYZ_DATA=/var/lib/deployz
CMD ["deployz", "serve"]
