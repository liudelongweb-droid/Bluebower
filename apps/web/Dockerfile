# Vite 产出静态文件，nginx 托管 —— 镜像 ~20MB。
# 这是 §9.1 不用 Next.js 的第三条理由：SSR 需要常驻 Node pod，
# 在成本敏感的 AKS 上差别实在。
FROM node:22-alpine AS builder

WORKDIR /app
COPY apps/web/package.json apps/web/package-lock.json* ./
RUN npm ci || npm install

COPY apps/web/ ./
RUN npm run build

# ───────────────────────────────────────────────────────── runtime
FROM nginx:1.27-alpine

# 非 root 运行：nginx 官方镜像的 unprivileged 变体需要改端口，
# 这里用 1.27-alpine + 指定 pid/temp 路径实现同等效果
RUN adduser -D -H -u 1001 -s /sbin/nologin web \
 && mkdir -p /var/cache/nginx /var/run \
 && chown -R web:web /var/cache/nginx /var/run /usr/share/nginx/html

COPY --from=builder /app/dist /usr/share/nginx/html
COPY apps/web/nginx.conf /etc/nginx/conf.d/default.conf

USER web
EXPOSE 8080

HEALTHCHECK --interval=30s --timeout=3s CMD wget -qO- http://127.0.0.1:8080/ >/dev/null || exit 1

CMD ["nginx", "-g", "daemon off;"]
