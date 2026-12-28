#!/bin/bash
set -euo pipefail
app_name=${APP_NAME:-material-checklist}
script_dir=$(cd -- "$(dirname -- "$0")" && pwd)
default_dir=$script_dir
if [[ -f "$script_dir/checklist.env.example" ]] && grep -q '^CHECKLIST_MODEL_API_KEY=' "$script_dir/checklist.env.example"; then
    default_dir="/data/deploy_$app_name"
fi
deploy_dir=${DEPLOY_DIR:-$default_dir}
printf 'Deployment directory: %s\nRuntime and logs: %s/runtime/\n' "$deploy_dir" "$deploy_dir"
docker ps -a --filter "name=^/${app_name}$"
docker logs --tail 200 "$app_name"
