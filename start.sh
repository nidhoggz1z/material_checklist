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
api_port=${API_PORT:-18008}
environment=${CHECKLIST_ENV:-production}
case "$environment" in development|uat|production) ;; *) exit 1 ;; esac

if [ ! -f "$deploy_dir/checklist.env" ] || [ ! -f "$deploy_dir/rules/publication.json" ] ||
   [ ! -d "$deploy_dir/credentials" ]; then
    printf 'Missing checklist.env, rule publication, or credentials under %s.\n' "$deploy_dir" >&2
    exit 1
fi
deploy_dir=$(cd "$deploy_dir" && pwd)
docker image inspect "${app_name}:${version}" >/dev/null
runtime="$deploy_dir/runtime"
log_dir="$runtime/$environment/logs"
for path in "$runtime" "$runtime/$environment" "$runtime/$environment/data" "$log_dir"; do
    [[ ! -L "$path" ]] || { echo "Refusing symlink: $path" >&2; exit 1; }
done
mkdir -p "$runtime/$environment"/{data,logs,rules,credentials}
config=(--env-file "$deploy_dir/checklist.env")
if "$mineru"; then
    # Keep an explicitly selected group on subsequent upgrades. sudo records the caller's group.
    if [[ -n "${LOG_GROUP:-}" ]]; then
        group_entry=$(getent group "$LOG_GROUP") || { echo "Unknown LOG_GROUP" >&2; exit 1; }
        log_gid=$(cut -d: -f3 <<< "$group_entry")
    elif [[ -g "$log_dir" ]]; then
        log_gid=$(stat -c %g "$log_dir")
    else
        log_gid=${SUDO_GID:-$(id -g)}
        if [[ "$log_gid" == 0 ]]; then log_gid=$(stat -c %g "$deploy_dir"); fi
    fi
    [[ "$log_gid" =~ ^[0-9]+$ ]] || exit 1
    printf 'Host logs: %s (reader GID %s)\n' "$log_dir" "$log_gid"
    if [[ "$log_gid" == 0 ]]; then echo 'Set LOG_GROUP to the operator group for non-root access.' >&2; fi
    config=(
        --mount "type=bind,source=$deploy_dir/checklist.env,target=/etc/checklist.env,readonly"
        -e CHECKLIST_CONFIG_FILE=/etc/checklist.env -e CHECKLIST_OCR_BACKEND=mineru
        -e CHECKLIST_DEFAULT_DETAILED_LOGS=true
    )
    docker run --rm -i --network none "${config[@]}" \
        -e CHECKLIST_ENV="$environment" -e CHECKLIST_ROOT=/var/lib/checklist \
        --mount "type=bind,source=$runtime,target=/var/lib/checklist" -e LOG_GID="$log_gid" \
        --mount "type=bind,source=$deploy_dir/credentials,target=/var/lib/checklist/$environment/credentials,readonly" \
        --entrypoint python "$app_name:$version" -B - <<'PY'
import os
import stat
import sys
import tempfile
from checklist.ports import SystemClock
from checklist.runtime_config import network_configuration
from checklist.settings import Settings, service_environment
from checklist.sources.mineru import create_ocr

step = "checklist.env"
try:
    env = service_environment()
    if "CHECKLIST_MODEL_API_KEY" in env:
        required = ("MODEL_URL", "MODEL_NAME", "MODEL_API_KEY", "IMAGE_URL", "MINERU_URL", "CP_URL")
        missing = ["CHECKLIST_" + key for key in required if not env.get("CHECKLIST_" + key)]
        if missing:
            sys.exit("请填写 checklist.env 中的 " + ", ".join(missing))
    if any(".example.invalid" in env.get("CHECKLIST_" + key, "") for key in
           ("MODEL_URL", "IMAGE_URL", "CP_URL", "MINERU_URL")):
        sys.exit("请将 checklist.env 中的示例地址改为真实接口地址")
    site = Settings.from_env(env)
    step = "模型、影像或回调配置"
    network_configuration(site, env, SystemClock())
    step = "MinerU 配置"
    create_ocr(site, env).prepare()
    step = str(site.logs_dir)
    gid = int(os.environ["LOG_GID"])
    logs = site.logs_dir
    if any(p.is_symlink() for p in (logs.parent, logs, site.data_dir)):
        sys.exit("Refusing linked runtime directory")
    site.data_dir.chmod(0o700)
    for parent in (logs.parent.parent, logs.parent):
        os.chown(parent, -1, gid)
        parent.chmod(0o750)
    # Migrate older owner-only logs once, without following symlinks or hard links.
    if stat.S_IMODE(logs.stat().st_mode) != 0o2750 or logs.stat().st_gid != gid:
        for base, dirs, files, fd in os.fwalk(logs, topdown=False, follow_symlinks=False):
            for name in files:
                info = os.stat(name, dir_fd=fd, follow_symlinks=False)
                if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                    continue
                flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
                with os.fdopen(os.open(name, flags, dir_fd=fd), "rb") as stream:
                    if not os.path.samestat(info, os.fstat(stream.fileno())):
                        sys.exit("Log changed during permission migration")
                    os.fchown(stream.fileno(), -1, gid)
                    os.fchmod(stream.fileno(), 0o640)
            os.fchown(fd, -1, gid)
            os.fchmod(fd, 0o2750)
    with tempfile.NamedTemporaryFile(dir=logs) as probe:
        probe.write(b"ok")
        probe.flush()
        os.fsync(probe.fileno())
        if os.fstat(probe.fileno()).st_gid != gid:
            sys.exit("Log directory does not inherit the reader group")
except Exception as exc:
    sys.exit(f"检查失败，查看 {step} ({type(exc).__name__})")
PY
fi
if docker container inspect "$app_name" >/dev/null 2>&1; then
    if "$mineru"; then
        current=$(docker inspect --format '{{range .Mounts}}{{if eq .Destination "/var/lib/checklist"}}{{.Source}}{{end}}{{end}}' "$app_name")
        if [[ "$current" != "$deploy_dir/runtime" ]]; then
            echo "Existing container uses a different data directory. Check DEPLOY_DIR." >&2
            exit 1
        fi
    fi
    docker stop --time 30 "$app_name"
    docker rm "$app_name"
fi
docker run -d \
    --name "$app_name" \
    -p "${api_port}:8000" \
    "${config[@]}" \
    -e CHECKLIST_ENV="$environment" -e CHECKLIST_ROOT=/var/lib/checklist \
    --mount "type=bind,source=$deploy_dir/runtime,target=/var/lib/checklist" \
    --mount "type=bind,source=$deploy_dir/rules,target=/var/lib/checklist/$environment/rules,readonly" \
    --mount "type=bind,source=$deploy_dir/credentials,target=/var/lib/checklist/$environment/credentials,readonly" \
    --restart unless-stopped --stop-timeout 30 \
    --log-driver json-file --log-opt max-size=100m --log-opt max-file=3 \
    "${app_name}:${version}"

if "$mineru"; then
    for ((i=0; i<60; i++)); do
        if docker exec "$app_name" python -c "from urllib.request import urlopen; urlopen('http://127.0.0.1:8000/ready',timeout=2).close()" 2>/dev/null; then
            instance=$(docker exec "$app_name" python -c "import json,urllib.request; print(json.load(urllib.request.urlopen('http://127.0.0.1:8000/health',timeout=3))['instanceId'])")
            if [[ ! "$instance" =~ ^[0-9a-f]{32}$ ]] || ! grep -Fq "$instance" "$log_dir/service.json"; then
                echo "Log mount verification failed: $log_dir/service.json. Check docker logs $app_name." >&2
                exit 1
            fi
            echo "Ready on port $api_port. Instance $instance verified in $log_dir/service.json"
            exit 0
        fi
        sleep 2
    done
    echo "Not ready. Run bash show.sh for logs." >&2
    exit 1
fi
