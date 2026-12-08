#!/bin/bash

sed -i "s/\${CLOUDFLARE_ACCOUNT_ID}/$CLOUDFLARE_ACCOUNT_ID/g" /app/litellm_config.yaml

litellm --config /app/litellm_config.yaml --port 4000 &
sleep 5

LOCAL_HOST="127.0.0.1"
LOCAL_PORT="4000"
LITELLM_URL="http://${LOCAL_HOST}:${LOCAL_PORT}/v1"

# Направляем запросы OpenAI-провайдера бота в наш локальный LiteLLM
sed -i "s|https://openai.com|${LITELLM_URL}|g" /app/bot/providers/*.py 2>/dev/null || true

export BOT_TOKEN=$TELEGRAM_BOT_TOKEN
export TELEGRAM_BOT_TOKEN=$TELEGRAM_BOT_TOKEN
export OPENAI_API_KEY=$LITELLM_MASTER_KEY
export OPENAI_BASE_URL=$LITELLM_URL
export DEFAULT_MODEL="gpt-4o"
export ENABLE_WEB_SEARCH="true"

python3 -m http.server ${PORT:-10000} &
cd /app/bot && python3 main.py
