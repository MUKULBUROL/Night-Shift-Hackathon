FROM node:22-alpine

WORKDIR /app/omega_runtime

COPY --chown=node:node package.json package-lock.json ./
RUN npm ci --omit=dev --ignore-scripts

COPY --chown=node:node omega.studio.json ./
COPY --chown=node:node lib ./lib
COPY --chown=node:node workflows ./workflows
COPY --chown=node:node scripts ./scripts

RUN chown -R node:node /app/omega_runtime
USER node

ENV OMEGA_HOST=0.0.0.0
ENV OMEGA_PORT=4180
ENV OMEGA_FI_TRACING=off

EXPOSE 4180

CMD ["node", "./scripts/serve.mjs"]
