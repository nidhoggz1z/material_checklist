#!/bin/bash
set -euo pipefail
app_name=${APP_NAME:-material-checklist}
script_dir=$(cd -- "$(dirname -- "$0")" && pwd)
default_dir=$script_dir
if [[ -f "$script_dir/checklist.env.example" ]] && grep -q '^CHECKLIST_MODEL_API_KEY=' "$script_dir/checklist.env.example"; then
    default_dir="/data/deploy_$app_name"
fi
deploy_dir=${DEPLOY_DIR:-$default_dir}
docker ps -a --filter "name=^/${app_name}$"
docker inspect --format 'Image: {{.Config.Image}} {{.Image}}' "$app_name"
runtime=$(docker inspect --format '{{range .Mounts}}{{if eq .Destination "/var/lib/checklist"}}{{.Source}}{{end}}{{end}}' "$app_name")
environment=$(docker exec "$app_name" printenv CHECKLIST_ENV) || environment=production
log_dir="$runtime/$environment/logs"
printf 'Host logs: %s\n' "$log_dir"
if [[ "$runtime" != "$deploy_dir/runtime" ]]; then echo "Warning: expected $deploy_dir/runtime" >&2; fi
if [[ -n "$runtime" && -r "$log_dir/service.json" ]]; then cat "$log_dir/service.json"; echo; fi
docker exec "$app_name" python -c "from urllib.request import urlopen; print(urlopen('http://127.0.0.1:8000/health',timeout=3).read().decode())" || true
docker logs --tail 200 "$app_name"
