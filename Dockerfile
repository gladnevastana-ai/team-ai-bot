FROM python:3.12-slim
WORKDIR /app
RUN apt-get update && apt-get install -y --no-install-recommends git ffmpeg curl fonts-dejavu-core && rm -rf /var/lib/apt/lists/*
# Existing deployments can keep the working upstream checkout by setting its commit SHA.
# Empty build arguments retain compatibility with the earlier Render installation.
ARG ANYAICHAT_REF=""
ARG LITELLM_VERSION=""
RUN if [ -n "$ANYAICHAT_REF" ]; then \
      git init /app/bot && git -C /app/bot remote add origin https://github.com/sudoAlireza/AnyAIChat.git && \
      git -C /app/bot fetch --depth 1 origin "$ANYAICHAT_REF" && git -C /app/bot checkout --detach FETCH_HEAD; \
    else git clone --depth 1 https://github.com/sudoAlireza/AnyAIChat.git /app/bot; fi && \
    echo "TBM upstream commit:" && git -C /app/bot rev-parse HEAD
RUN pip install --no-cache-dir -r /app/bot/requirements.txt "litellm[proxy]${LITELLM_VERSION:+==$LITELLM_VERSION}" 'python-telegram-bot[webhooks]' openpyxl python-docx python-pptx pypdf reportlab defusedxml pillow cryptography
RUN python -m pip freeze --all > /app/dependencies.lock.txt && \
    python -c "from importlib.metadata import version; print('TBM dependency versions:', 'litellm', version('litellm'), 'python-telegram-bot', version('python-telegram-bot'))"
COPY patch_bot.py litellm_config.yaml start.sh /app/
COPY tbm_fast.py /app/bot/tbm_fast.py
COPY tbm_pro.py office_engine.py tbm_ultimate.py tbm_image.py tbm_memory.py tbm_stability.py tbm_tools.py tbm_agents.py tbm_retry.py tbm_quality.py tbm_analytics.py tbm_deep.py tbm_static.py tbm_router28.py tbm_verify281.py tbm_provider282.py tbm_quota282.py tbm_core285.py tbm_core286.py tbm_core287.py tbm_validate287.py /app/bot/
RUN python /app/patch_bot.py && sed -i 's/\r$//' /app/start.sh && chmod +x /app/start.sh
CMD ["bash", "/app/start.sh"]
