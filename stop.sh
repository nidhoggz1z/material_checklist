#!/bin/bash
set -euo pipefail
app_name=${APP_NAME:-material-checklist}
docker stop --time 30 "$app_name"
docker rm "$app_name"
echo 'Container stopped and removed; mounted data retained.'
