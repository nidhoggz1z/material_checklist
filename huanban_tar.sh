#!/bin/bash
set -euo pipefail

app_name=${APP_NAME:-material-checklist}
version=${VERSION:-1.0}
[[ "$app_name" =~ ^[a-z0-9][a-z0-9_.-]*$ && "$version" =~ ^[a-zA-Z0-9_][a-zA-Z0-9_.-]*$ ]] || exit 1
script_dir=$(cd -- "$(dirname -- "$0")" && pwd)
context=${BUILD_CONTEXT:?Set BUILD_CONTEXT to the staged offline context}
rules=${RULES_ARCHIVE:?Set RULES_ARCHIVE to a separately verified internal rule version archive}
cd "$script_dir"
[[ -f "$context/SHA256SUMS" && -f "$rules" && -f "$rules.sha256" ]]
(cd "$context" && sha256sum -c SHA256SUMS)
(cd "$(dirname -- "$rules")" && sha256sum -c "$(basename -- "$rules").sha256")

output_dir="$script_dir/dist/${app_name}-${version}"
image_file="${app_name}-${version}.tar.gz"
mkdir -p "$output_dir"
stage=$(mktemp -d "$output_dir/.pack.XXXXXX")
trap 'rm -rf -- "$stage"' EXIT

docker build --platform linux/amd64 --network none --provenance=false \
    --tag "${app_name}:${version}" --progress=plain "$@" "$context"
docker image inspect "${app_name}:${version}" --format '{{.Id}}' > "$stage/image.id"
compressor=gzip
if command -v pigz >/dev/null; then compressor=pigz; fi
docker save "${app_name}:${version}" | "$compressor" > "$stage/$image_file"

scripts=(release.sh restore.sh rollback.sh show.sh start.sh stop.sh)
cp -- "${scripts[@]}" DEPLOYMENT.md "$stage/"
cp -- "$context/SHA256SUMS" "$stage/build-SHA256SUMS"
# Supply the site address at packaging time without storing it in public sources.
if [[ -n "${MINERU_URL:-}" ]]; then
    [[ "$MINERU_URL" =~ ^[[:alnum:]_.:/-]+$ ]] || exit 1
    sed "s|^CHECKLIST_MINERU_URL=.*|CHECKLIST_MINERU_URL=$MINERU_URL|" \
        deploy/config.mineru.env.example > "$stage/checklist.env.example"
else
    cp -- deploy/config.mineru.env.example "$stage/checklist.env.example"
fi
printf '%s\n' "$version" > "$stage/image.version"
mkdir "$stage/internal"
cp -- "$rules" "$stage/internal/rules.tar"
cp -- "$context/requirements-linux-amd64.txt" "$stage/internal/"
cp -a -- "$context/wheelhouse" "$stage/internal/"
(cd "$stage/internal" && sha256sum rules.tar requirements-linux-amd64.txt wheelhouse/*.whl > SHA256SUMS)
tar -C "$stage" -cf "$stage/huanban.tar" \
    "$image_file" image.id image.version checklist.env.example build-SHA256SUMS "${scripts[@]}" DEPLOYMENT.md internal
(
    cd "$stage"
    split -b 1024M -d -a 3 huanban.tar huanban.tar_
    sha256sum huanban.tar huanban.tar_* > SHA256SUMS
)
rm -f -- "$output_dir"/huanban.tar_*
mv -- "$stage/huanban.tar" "$stage/"huanban.tar_* "$stage/SHA256SUMS" "$output_dir/"
printf 'Offline package: %s/huanban.tar\n' "$output_dir"
