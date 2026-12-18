FROM node:22-alpine

ARG TIRION_VERSION=latest

RUN apk add --no-cache \
    bash \
    ca-certificates \
    curl \
    git \
    gpgv \
    && addgroup -g 10001 -S sandbox \
    && adduser -u 10001 -S -G sandbox -h /home/sandbox sandbox \
    && mkdir -p /workspace /home/sandbox/.tirion/config /tmp \
    && chown -R 10001:10001 /workspace /home/sandbox /tmp

# Install Tirion CLI binary into /usr/local/bin/tirion via official SonarSource release installer
RUN set -eux; \
    curl --proto '=https' --tlsv1.2 -fsSL https://raw.githubusercontent.com/tirioncode/tirion/main/install.sh -o /tmp/tirion-install.sh; \
    if [ "$TIRION_VERSION" = "latest" ]; then \
        TIRION_INSTALL_DIR=/usr/local/bin TIRION_INSTALL_NO_SHELL_UPDATE=1 \
            sh /tmp/tirion-install.sh --no-app --no-shell-update; \
    else \
        TIRION_INSTALL_DIR=/usr/local/bin TIRION_INSTALL_NO_SHELL_UPDATE=1 \
            sh /tmp/tirion-install.sh --no-app --no-shell-update --version "$TIRION_VERSION"; \
    fi; \
    rm -f /tmp/tirion-install.sh; \
    chmod 0755 /usr/local/bin/tirion; \
    /usr/local/bin/tirion --version

USER 10001:10001
WORKDIR /workspace

ENV HOME=/home/sandbox
ENV TIRION_HOME=/home/sandbox/.tirion
ENV GIT_TERMINAL_PROMPT=0
ENV LANG=C.UTF-8
ENV CI=true
ENV TIRION_TELEMETRY_ENABLED=false
ENV TIRION_TRACE_UPLOADS_ENABLED=false

CMD ["sleep", "1800"]
