FROM debian:bookworm-slim
RUN apt-get update && apt-get install -y --no-install-recommends python3 ca-certificates curl xz-utils \
 && rm -rf /var/lib/apt/lists/*
RUN mkdir -p /app/stockfish && cd /tmp \
 && curl -sL -o sf.tar.gz https://github.com/official-stockfish/Stockfish/releases/download/sf_19/stockfish-linux-x86-64-universal.tar.gz \
 && tar xzf sf.tar.gz \
 && cp stockfish/stockfish-linux-x86-64-universal /app/stockfish/ \
 && chmod +x /app/stockfish/stockfish-linux-x86-64-universal \
 && rm -rf /tmp/sf.tar.gz /tmp/stockfish
WORKDIR /app
COPY bot.py /app/bot.py
COPY config.json /app/config.json
ENV PYTHONUNBUFFERED=1
CMD ["python3", "/app/bot.py"]

EXPOSE 8080
