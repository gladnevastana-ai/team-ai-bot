FROM python:3.12-slim
WORKDIR /app
RUN apt-get update && apt-get install -y --no-install-recommends git ffmpeg curl fonts-dejavu-core && rm -rf /var/lib/apt/lists/*
RUN git clone --depth 1 https://github.com/sudoAlireza/AnyAIChat.git /app/bot
RUN pip install --no-cache-dir -r /app/bot/requirements.txt 'litellm[proxy]' 'python-telegram-bot[webhooks]' openpyxl python-docx python-pptx pypdf reportlab defusedxml pillow cryptography
COPY patch_bot.py litellm_config.yaml start.sh /app/
COPY tbm_fast.py /app/bot/tbm_fast.py
COPY tbm_pro.py office_engine.py tbm_ultimate.py tbm_image.py tbm_memory.py tbm_stability.py tbm_tools.py tbm_agents.py tbm_retry.py tbm_quality.py tbm_analytics.py tbm_deep.py tbm_static.py tbm_router28.py tbm_verify281.py /app/bot/
RUN python /app/patch_bot.py && sed -i 's/\r$//' /app/start.sh && chmod +x /app/start.sh
CMD ["bash", "/app/start.sh"]
