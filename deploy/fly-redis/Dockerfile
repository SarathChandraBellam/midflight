FROM redis:7-alpine
# Private to the Fly organization's network, and password protected.
CMD ["sh", "-c", "exec redis-server --appendonly yes --dir /data --bind 0.0.0.0 :: --protected-mode no --requirepass \"$REDIS_PASSWORD\""]
