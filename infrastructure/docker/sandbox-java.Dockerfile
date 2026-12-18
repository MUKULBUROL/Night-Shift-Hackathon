# Hardened non-root Java 21 + Maven sandbox base image for offline untrusted execution
FROM maven:3.9.9-eclipse-temurin-21-alpine

RUN apk add --no-cache git ca-certificates \
    && addgroup -g 10001 -S sandbox \
    && adduser -u 10001 -S sandbox -G sandbox \
    && mkdir -p /workspace /tmp/m2 /opt/m2-cache/repository /tmp/warmup/src/main/java/com/caretaker/warmup /tmp/warmup/src/test/java/com/caretaker/warmup \
    && chown -R sandbox:sandbox /workspace /tmp/m2

COPY infrastructure/docker/warmup-pom.xml /tmp/warmup/pom.xml
COPY infrastructure/docker/maven-offline-settings.xml /opt/m2-cache/settings.xml

RUN printf 'package com.caretaker.warmup;\npublic class WarmupApp { public int add(int a, int b) { return a + b; } }\n' \
        > /tmp/warmup/src/main/java/com/caretaker/warmup/WarmupApp.java \
    && printf 'package com.caretaker.warmup;\nimport org.junit.jupiter.api.Test;\nclass WarmupTest { @Test void ok() {} }\n' \
        > /tmp/warmup/src/test/java/com/caretaker/warmup/WarmupTest.java \
    && mvn -B -f /tmp/warmup/pom.xml -Dmaven.repo.local=/opt/m2-cache/repository \
        dependency:go-offline test-compile test \
        org.jacoco:jacoco-maven-plugin:0.8.12:report \
        org.apache.maven.plugins:maven-checkstyle-plugin:3.5.0:checkstyle \
        org.apache.maven.plugins:maven-checkstyle-plugin:3.5.0:check -Dcheckstyle.failOnViolation=false \
        org.apache.maven.plugins:maven-pmd-plugin:3.25.0:pmd \
        com.github.spotbugs:spotbugs-maven-plugin:4.8.6.4:spotbugs \
    && find /opt/m2-cache/repository -name '_remote.repositories' -delete \
    && find /opt/m2-cache/repository -name '*.lastUpdated' -delete \
    && rm -rf /tmp/warmup \
    && chmod -R a+rX /opt/m2-cache

ENV HOME=/tmp/m2
ENV MAVEN_CONFIG=/tmp/m2/.m2
ENV GIT_TERMINAL_PROMPT=0
WORKDIR /workspace
USER 10001:10001
