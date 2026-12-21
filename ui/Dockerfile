FROM node:20-alpine AS builder

WORKDIR /app

COPY package.json ./
RUN npm install --no-audit --no-fund

COPY tsconfig.json vite.config.ts index.html ./
COPY src ./src

RUN npm run build

FROM nginxinc/nginx-unprivileged:1.27-alpine

COPY --from=builder /app/dist /usr/share/nginx/html
COPY nginx.conf.template /etc/nginx/templates/default.conf.template

ENV INGESTION_API_URL=http://durag-ingestion:8000 \
    QUERY_API_URL=http://durag-query:8001 \
    NGINX_ENVSUBST_FILTER="INGESTION_API_URL|QUERY_API_URL"

EXPOSE 3000
