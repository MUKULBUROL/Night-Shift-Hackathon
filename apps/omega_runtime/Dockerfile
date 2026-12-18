FROM node:22-alpine

WORKDIR /app/omega_runtime

COPY package.json package-lock.json* ./
RUN npm install --omit=dev

COPY omega.studio.json ./
COPY lib ./lib
COPY workflows ./workflows
COPY scripts ./scripts

ENV OMEGA_HOST=0.0.0.0
ENV OMEGA_PORT=4180
ENV OMEGA_FI_TRACING=off

EXPOSE 4180

CMD ["node", "./scripts/serve.mjs"]
