FROM python:3.11-slim

WORKDIR /app

RUN apt-get update && apt-get install -y git ffmpeg && rm -rf /var/lib/apt/lists/*
RUN pip install --no-cache-dir 'litellm[proxy]'

ENV REPO_HOST="github.com"
ENV REPO_PATH="sudoAlireza/AnyAIChat.git"
RUN git clone "https://${REPO_HOST}/${REPO_PATH}" /app/bot
RUN pip install --no-cache-dir -r /app/bot/requirements.txt

COPY litellm_config.yaml /app/litellm_config.yaml
COPY start.sh /app/start.sh
RUN sed -i 's/\r$//' /app/start.sh && chmod +x /app/start.sh

CMD ["bash", "/app/start.sh"]
