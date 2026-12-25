#!/bin/bash
# On the dedicated Azure machine the lab runs on the host, so no inner VM is needed. This stands in for
# limactl and supports only the calls that lab/gate.sh and the read-only telemetry code make.
set -euo pipefail
[[ $(hostname) == prove-azure ]] || { echo "Denied outside prove-azure" >&2; exit 2; }
command=${1-}
shift || true
case "$command" in
  create) mkdir -p "$LIMA_HOME/prove" ;;
  start|stop) ;;
  shell)
    [[ ${1-} == --workdir=* && ${2-} == prove ]] || { echo "Denied unknown shell call" >&2; exit 2; }
    cd "${1#--workdir=}"
    shift 2
    exec "$@" ;;
  delete)
    sudo kind delete cluster --name prove
    rmdir "$LIMA_HOME/prove" ;;
  *) echo "Denied unknown limactl command" >&2; exit 2 ;;
esac
