#!/usr/bin/env bash
# Usage: ./setup.sh NAME
# Create a kind cluster with the PostgreSQL operator and its backup plugin, and start
# the backup store. The store is a container outside every cluster, so it survives them.
set -euo pipefail
NAME=$1
CERT_MANAGER=1.22.0
CNPG=1.31.0
BARMAN_PLUGIN=0.16.0
# RustFS 1.0.4, pinned to the image that the backup plugin's own tests use.
STORE_IMAGE=docker.io/rustfs/rustfs@sha256:a9b705b9256be756802a60f3498abdc543918b5b5a4437a57a541e89e733c74d

k() { kubectl --context "kind-$NAME" "$@"; }
retry() { for _ in $(seq 20); do "$@" && return; sleep 3; done; return 1; }

kind create cluster --name "$NAME" --wait 3m

if ! docker inspect backup-store >/dev/null 2>&1; then
  # Lab only: fixed credentials and no TLS. The store is reachable only on the kind network.
  docker run -d --name backup-store --network kind --user 0 --entrypoint /usr/bin/rustfs \
    -e RUSTFS_ADDRESS=:9000 -e RUSTFS_VOLUMES=/data -e RUSTFS_REGION=us-east-1 \
    -e RUSTFS_CONSOLE_ENABLE=false -e RUSTFS_OBS_LOG_DIRECTORY=/tmp \
    -e RUSTFS_ACCESS_KEY=labaccess -e RUSTFS_SECRET_KEY=labsecret123 "$STORE_IMAGE"
fi
STORE_IP=$(docker inspect -f '{{.NetworkSettings.Networks.kind.IPAddress}}' backup-store)

k apply --server-side -f "https://github.com/cert-manager/cert-manager/releases/download/v$CERT_MANAGER/cert-manager.yaml"
k apply --server-side -f "https://raw.githubusercontent.com/cloudnative-pg/cloudnative-pg/release-${CNPG%.*}/releases/cnpg-$CNPG.yaml"
k rollout status -n cert-manager deployment/cert-manager-webhook --timeout=5m
k rollout status -n cnpg-system deployment/cnpg-controller-manager --timeout=5m
# The webhooks can refuse requests for a few seconds after they start.
retry k apply --server-side -f "https://github.com/cloudnative-pg/plugin-barman-cloud/releases/download/v$BARMAN_PLUGIN/manifest.yaml"
k rollout status -n cnpg-system deployment/barman-cloud --timeout=5m

k create secret generic backup-store --from-literal=user=labaccess --from-literal=password=labsecret123
retry k apply -f - <<YAML
apiVersion: barmancloud.cnpg.io/v1
kind: ObjectStore
metadata: {name: backup-store}
spec:
  configuration:
    destinationPath: s3://backups/
    endpointURL: http://$STORE_IP:9000
    s3Credentials:
      accessKeyId: {name: backup-store, key: user}
      secretAccessKey: {name: backup-store, key: password}
    wal: {compression: gzip}
YAML
