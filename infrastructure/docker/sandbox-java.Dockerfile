# Hardened non-root Java 21 + Maven sandbox base image for untrusted repository execution
FROM maven:3.9.9-eclipse-temurin-21-alpine

RUN addgroup -g 10001 -S sandbox \
    && adduser -u 10001 -S sandbox -G sandbox \
    && mkdir -p /workspace /tmp/m2 \
    && chown -R sandbox:sandbox /workspace /tmp/m2

ENV HOME=/tmp/m2
WORKDIR /workspace
USER 10001:10001
