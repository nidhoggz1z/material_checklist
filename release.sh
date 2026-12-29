#!/bin/bash
set -euo pipefail

app_name=${APP_NAME:-material-checklist}
script_dir=$(cd -- "$(dirname -- "$0")" && pwd)
mineru=false
default_dir=$script_dir
if [[ -f "$script_dir/checklist.env.example" ]] && grep -q '^CHECKLIST_MODEL_API_KEY=' "$script_dir/checklist.env.example"; then
    mineru=true
    default_dir="/data/deploy_$app_name"
fi
deploy_dir=${DEPLOY_DIR:-$default_dir}
version=${VERSION:-}
if [[ -z "$version" && -f "$script_dir/image.version" ]]; then
    version=$(<"$script_dir/image.version")
fi
version=${version:-1.0}
[[ "$version" =~ ^[a-zA-Z0-9_][a-zA-Z0-9_.-]*$ ]] || exit 1
cd "$script_dir"
(cd internal && sha256sum -c SHA256SUMS)
docker load -i "${app_name}-${version}.tar.gz"
loaded=$(docker image inspect "${app_name}:${version}" --format '{{.Id}}')
if [[ "$loaded" != "$(cat image.id)" ]]; then
    # Classic Docker reports the config digest instead of the OCI manifest digest.
    config=$(tar -xOzf "${app_name}-${version}.tar.gz" manifest.json |
        sed -nE 's/.*"Config":[[:space:]]*"blobs\/sha256\/([a-f0-9]{64})".*/\1/p')
    [[ "$config" =~ ^[a-f0-9]{64}$ && "$loaded" == "sha256:$config" ]] || exit 1
fi
mkdir -p "$deploy_dir"
deploy_dir=$(cd "$deploy_dir" && pwd)
if [ "$script_dir" != "$deploy_dir" ]; then
    cp -- start.sh stop.sh show.sh restore.sh rollback.sh DEPLOYMENT.md checklist.env.example image.version "$deploy_dir/"
fi

if "$mineru"; then
    umask 077
    mkdir -p "$deploy_dir"/{credentials,runtime,rules}
    if [[ -z "$(ls -A "$deploy_dir/rules")" ]]; then
        tar --no-same-owner -xf internal/rules.tar -C "$deploy_dir/rules"
    elif [[ -f "$deploy_dir/rules/publication.json" ]]; then
        docker run --rm --network none --user "$(id -u):$(id -g)" \
            --mount "type=bind,source=$script_dir/internal/rules.tar,target=/tmp/rules.tar,readonly" \
            --mount "type=bind,source=$deploy_dir/rules,target=/rules" \
            "$app_name:$version" python -B -m checklist.catalog.upgrade
    fi
    [[ -f "$deploy_dir/rules/publication.json" ]] || { echo "Incomplete rules preserved, check $deploy_dir/rules" >&2; exit 1; }
    if [[ ! -e "$deploy_dir/checklist.env" ]]; then
        cp checklist.env.example "$deploy_dir/checklist.env"
    fi
    chmod 600 "$deploy_dir/checklist.env"
    printf 'Image loaded. Edit %s/checklist.env, then run bash start.sh.\n' "$deploy_dir"
    exit 0
fi

export APP_NAME="$app_name" VERSION="$version" DEPLOY_DIR="$deploy_dir"
if [ -f "$deploy_dir/checklist.env" ]; then
    bash "$deploy_dir/start.sh"
else
    printf 'Image loaded. Configure %s/checklist.env, rules and credentials before running start.sh.\n' "$deploy_dir"
fi
