#!/usr/bin/env bash
set -Eeuo pipefail
: "${TELEGRAM_BOT_TOKEN:?Missing TELEGRAM_BOT_TOKEN}"
: "${AUTHORIZED_USER:?Missing AUTHORIZED_USER}"
: "${LITELLM_MASTER_KEY:?Missing LITELLM_MASTER_KEY}"
export GROQ_KEY="${GROQ_KEY:-${GROQ_API_KEY:-}}"
: "${GROQ_KEY:?Missing GROQ_KEY or GROQ_API_KEY}"
export OPENAI_API_KEY="$LITELLM_MASTER_KEY"
export OPENAI_BASE_URL=http://127.0.0.1:4000/v1
export TBM_ROUTER_V2="${TBM_ROUTER_V2:-true}"
export LANGUAGE=ru ALLOW_ALL_USERS=false DEFAULT_API_PROVIDER=openai
# No public file listing; health endpoint serves only a fixed response.
export TBM_WEBHOOK="${TBM_WEBHOOK:-false}"
export TBM_WEBHOOK="${TBM_WEBHOOK,,}"
cd /app/bot
python -m tbm_memory
cd /app
health_pid=''
if [[ "${TBM_WEBHOOK:-false}" != true ]]; then
python -u - <<'PY' &
import os
from http.server import BaseHTTPRequestHandler, HTTPServer
class Health(BaseHTTPRequestHandler):
    def do_HEAD(self):
        self.respond(False)
    def do_GET(self):
        self.respond(True)
    def respond(self, body):
        if self.path not in ('/', '/healthz'):
            self.send_error(404); return
        self.send_response(200)
        self.end_headers()
        if body: self.wfile.write(b'TBM service running')
HTTPServer(('0.0.0.0', int(os.getenv('PORT','10000'))), Health).serve_forever()
PY
health_pid=$!
fi
# Omit unconfigured routes, substitute account ID without shell interpolation.
python - <<'PY'
import os, re, yaml
from pathlib import Path
p = Path('/app/litellm_config.yaml')
c = yaml.safe_load(p.read_text())
models = []
for m in c['model_list']:
    params = m['litellm_params']
    if m['model_name'] == 'gemini-reserve' and (os.getenv('TBM_ENABLE_GEMINI','false').lower() != 'true' or os.getenv('TBM_GEMINI_FREE_CONFIRMED','false').lower() != 'true'):
        continue
    key = params['api_key'].split('/')[-1]
    if not os.getenv(key):
        continue
    if 'api_base' in params:
        account = os.getenv('CLOUDFLARE_ACCOUNT_ID','')
        if not re.fullmatch(r'[0-9a-fA-F]{32}',account):
            continue
        params['api_base'] = params['api_base'].replace('${CLOUDFLARE_ACCOUNT_ID}',account)
    models.append(m)
c['model_list'] = models
names = {m['model_name'] for m in models}
c['router_settings']['fallbacks'] = [
    {'gpt-4o':[n for n in ('tbm-quality','openrouter-reserve','gemini-reserve') if n in names]},
    {'tbm-quality':[n for n in ('openrouter-reserve','gemini-reserve') if n in names]}
]
Path('/tmp/tbm-router.yaml').write_text(yaml.safe_dump(c))
print('TBM routes:', ', '.join(sorted(names)), flush=True)
PY
# LiteLLM may print provider error bodies (including generated source and prompt data).
# Default to suppressing raw proxy output; application logs retain sanitized route/status.
litellm --config /tmp/tbm-router.yaml --host 127.0.0.1 --port 4000 >/dev/null 2>&1 &
router_pid=$!
cleanup() {
  trap - TERM INT EXIT
  if [[ -n "${bot_pid:-}" ]]; then kill -TERM "$bot_pid" 2>/dev/null || true; wait "$bot_pid" || true; fi
  kill "$router_pid" ${health_pid:+"$health_pid"} 2>/dev/null || true
}
trap cleanup EXIT
trap 'exit 143' TERM
trap 'exit 130' INT
ready=0
for i in $(seq 1 90); do
  kill -0 "$router_pid" || exit 1
  if curl -fsS --max-time 2 http://127.0.0.1:4000/health/liveliness >/dev/null 2>&1; then ready=1; break; fi
  sleep 1
done
[[ "$ready" == 1 ]] || { echo 'TBM router startup failed'; exit 1; }
echo 'TBM 2.8.6 Adaptive Generation & Provider Recovery — LiteLLM ready'
cd /app/bot
python -u main.py &
bot_pid=$!
wait -n "$router_pid" "$bot_pid" ${health_pid:+"$health_pid"}
echo "TBM child process ended unexpectedly" >&2
exit 1
