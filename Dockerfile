FROM python:3.12-slim
WORKDIR /app
RUN apt-get update && apt-get install -y --no-install-recommends git ffmpeg curl && rm -rf /var/lib/apt/lists/*
RUN git clone --depth 1 https://github.com/sudoAlireza/AnyAIChat.git /app/bot
RUN pip install --no-cache-dir -r /app/bot/requirements.txt 'litellm[proxy]'
COPY patch_bot.py litellm_config.yaml start.sh /app/
COPY tbm_fast.py /app/bot/tbm_fast.py
RUN python /app/patch_bot.py && sed -i 's/\r$//' /app/start.sh && chmod +x /app/start.sh
CMD ["bash", "/app/start.sh"]
