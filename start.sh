#!/usr/bin/env bash
set -Eeuo pipefail
: "${TELEGRAM_BOT_TOKEN:?Missing TELEGRAM_BOT_TOKEN}"
: "${AUTHORIZED_USER:?Missing AUTHORIZED_USER}"
: "${LITELLM_MASTER_KEY:?Missing LITELLM_MASTER_KEY}"
export GROQ_KEY="${GROQ_KEY:-${GROQ_API_KEY:-}}"
: "${GROQ_KEY:?Missing GROQ_KEY or GROQ_API_KEY}"
export OPENAI_API_KEY="$LITELLM_MASTER_KEY"
export OPENAI_BASE_URL=http://127.0.0.1:4000/v1
export LANGUAGE=ru ALLOW_ALL_USERS=false DEFAULT_API_PROVIDER=openai
# No public file listing; health endpoint serves only a fixed response.
python -u - <<'PY' &
import os
from http.server import BaseHTTPRequestHandler, HTTPServer
class Health(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.end_headers()
        self.wfile.write(b'TBM service running')
HTTPServer(('0.0.0.0', int(os.getenv('PORT','10000'))), Health).serve_forever()
PY
health_pid=$!
# Omit unconfigured routes, substitute account ID without shell interpolation.
python - <<'PY'
import os, re, yaml
from pathlib import Path
p = Path('/app/litellm_config.yaml')
c = yaml.safe_load(p.read_text())
models = []
for m in c['model_list']:
    params = m['litellm_params']
    key = params['api_key'].split('/')[-1]
    if not os.getenv(key):
        continue
    if 'api_base' in params:
        account = os.getenv('CLOUDFLARE_ACCOUNT_ID','')
        if not re.fullmatch(r'[0-9a-fA-F]{32}',account):
            continue
        params['api_base'] = params['api_base'].replace('${CLOUDFLARE_ACCOUNT_ID}',account)
    models.append(m)
# Add second Gemini deployment only if configured.
if os.getenv('GEMINI_KEY_2'):
    models.append({'model_name':'gemini-reserve','litellm_params':{'model':'gemini/gemini-2.5-flash','api_key':'os.environ/GEMINI_KEY_2'}})
c['model_list'] = models
names = {m['model_name'] for m in models}
c['router_settings']['fallbacks'] = [{'gpt-4o':[n for n in ('gemini-reserve','openrouter-reserve') if n in names]}]
Path('/tmp/tbm-router.yaml').write_text(yaml.safe_dump(c))
print('TBM routes:', ', '.join(sorted(names)), flush=True)
PY
litellm --config /tmp/tbm-router.yaml --host 127.0.0.1 --port 4000 &
router_pid=$!
trap 'kill "$router_pid" "$health_pid" ${bot_pid:-} 2>/dev/null || true' EXIT
ready=0
for i in $(seq 1 90); do
  kill -0 "$router_pid" || exit 1
  if curl -fsS --max-time 2 http://127.0.0.1:4000/health/liveliness >/dev/null 2>&1; then ready=1; break; fi
  sleep 1
done
[[ "$ready" == 1 ]] || { echo 'TBM router startup failed'; exit 1; }
echo 'TBM LiteLLM ready'
cd /app/bot
python -u main.py &
bot_pid=$!
wait -n "$router_pid" "$bot_pid" "$health_pid"
