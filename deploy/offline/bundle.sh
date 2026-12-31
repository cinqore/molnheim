#!/bin/sh
# Modified for Molnheim. Packs the image and the installer into one file, on a machine with internet access.
set -eu
fail() { echo "$*" >&2; exit 1; }
cd "$(dirname "$0")/../.."
[ "$#" -le 1 ] || fail "Usage: sh deploy/offline/bundle.sh [linux/amd64|linux/arm64]"
engine=${MOLNHEIM_ENGINE:-}
if [ -z "$engine" ]; then
    if docker info >/dev/null 2>&1; then engine=docker; else engine=podman; fi
fi
case "$engine" in docker|podman) ;; *) fail "Choose docker or podman" ;; esac
"$engine" info >/dev/null 2>&1 || fail "Start Docker or Podman first, and run this as a user who may use it."
revision=$(git rev-parse --short=12 HEAD 2>/dev/null || echo unknown)
tag=$(cat VERSION)-$revision
out=molnheim-offline.tar
work=$(mktemp -d)
trap 'rm -rf "$work" "$out.part"' EXIT
kit=$work/molnheim-offline
mkdir -p "$kit/images"
for file in install.sh update.sh docker-compose.yml .env.example; do cp "deploy/offline/$file" "$kit/"; done
if [ "$engine" = podman ]; then export BUILDAH_FORMAT=docker; fi
"$engine" build ${1:+--platform "$1"} --build-arg MOLNHEIM_REVISION="$revision" \
    --build-arg MOLNHEIM_CREATED="$(date -u +%Y-%m-%dT%H:%M:%SZ)" -t "molnheim:$tag" .
"$engine" save -o "$kit/images/molnheim-$tag.tar" "molnheim:$tag"
gzip "$kit/images/molnheim-$tag.tar"
tar -cf "$out.part" -C "$work" molnheim-offline
mv "$out.part" "$out"
echo "Made $out. Copy it to the machine without internet access."
