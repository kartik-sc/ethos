#!/usr/bin/env bash
# Isolated, resource-capped Linux box for sizing runs: a privileged Docker-in-Docker container with
# hard CPU and memory limits (no swap) and its own volume. Never touches the real Ethos stack.
#
#   MEM=2g CPUS=2 ops/bench/box.sh up      create the box and load the already-built images
#                                          (EXTRA_IMAGES="registry:2 ..." loads more)
#   ops/bench/box.sh down                  remove the box and its volume
set -Eeuo pipefail
export MSYS_NO_PATHCONV=1

BOX="${BOX:-ethos-bench-box}"
VOLUME="$BOX-docker"
MEM="${MEM:-2g}"
CPUS="${CPUS:-2}"
DOCKER_PORT="${DOCKER_PORT:-23750}"
WEB_PORT="${WEB_PORT:-18080}"
# shellcheck disable=SC2206  # EXTRA_IMAGES is a space-separated list on purpose
IMAGES=(ethos-backend:local ethos-web:local postgres:18-alpine caddy:2-alpine ${EXTRA_IMAGES:-})

up() {
  docker run -d --name "$BOX" --privileged \
    --memory "$MEM" --memory-swap "$MEM" --cpus "$CPUS" \
    -e DOCKER_TLS_CERTDIR= \
    -v "$VOLUME:/var/lib/docker" \
    -p "127.0.0.1:$DOCKER_PORT:2375" -p "127.0.0.1:$WEB_PORT:80" \
    docker:28-dind > /dev/null
  until docker exec "$BOX" docker info > /dev/null 2>&1; do sleep 1; done
  docker save "${IMAGES[@]}" | docker exec -i "$BOX" docker load | tail -n 4
  echo "box ready: $BOX ($CPUS cpu, $MEM, swap off); docker api on 127.0.0.1:$DOCKER_PORT"
}

down() {
  docker rm -f "$BOX" > /dev/null 2>&1 || true
  docker volume rm "$VOLUME" > /dev/null 2>&1 || true
}

"${1:-up}"
