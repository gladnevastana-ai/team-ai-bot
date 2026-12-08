dockerfile
FROM python:3.11-slim

WORKDIR /app

RUN apt-get update && apt-get install -y git ffmpeg && rm -rf /var/lib/apt/lists/*
RUN pip install --no-cache-dir 'litellm[proxy]'

RUN git clone https://github.com /app/bot
RUN pip install --no-cache-dir -r /app/bot/requirements.txt

COPY litellm_config.yaml /app/litellm_config.yaml
COPY start.sh /app/start.sh
RUN chmod +x /app/start.sh

CMD ["/app/start.sh"]
