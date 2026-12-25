set -euo pipefail
cd "$(dirname "$0")/.."
umask 077
export LIMA_HOME="$PWD/.lab/lima"
lima="$PWD/.lab/bin/limactl"
scenarios="clean_ad_1 clean_ad_2 clean_ad_3 clean_ad_4 clean_cart_1 clean_cart_2 clean_cart_3 \
clean_cart_4 clean_catalog_1 clean_catalog_2 clean_catalog_3 clean_catalog_4 \
clean_checkout_1 clean_checkout_2 clean_checkout_3 clean_checkout_4 clean_payment_1 \
clean_payment_2 clean_payment_3 clean_payment_4 clears_ad clears_cart \
clears_catalog_long clears_catalog_short clears_checkout_order clears_payment_long \
clears_payment_short deploy_ad deploy_cart deploy_catalog deploy_checkout \
deploy_checkout_payment deploy_payment_unreachable deploy_recommendation error_spike \
innocent_deploy remote_ad_api remote_ad_rpc remote_cart_checkout remote_catalog_api \
remote_payment_checkout remote_symptom remote_unreachable_api remote_unreachable_rpc \
self_clearing spike_catalog_cart spike_catalog_payment spike_catalog_unreachable \
spike_frontend_ad spike_frontend_cart spike_frontend_catalog spike_frontend_payment \
two_ad_catalog two_ad_payment two_cart_ad two_catalog_ad two_catalog_unreachable \
two_faults two_payment_ad two_payment_catalog"
flags="productCatalogFailure cartFailure paymentFailure paymentUnreachable adFailure"
services="accounting ad cart checkout currency email fraud-detection frontend frontend-proxy \
image-provider payment product-catalog product-reviews quote recommendation shipping"

case "${1-}" in
  env-up)
    if [[ ! -x "$lima" ]]; then
      mkdir -p .lab
      curl -fsSL --retry 3 https://github.com/lima-vm/lima/releases/download/v1.2.1/lima-1.2.1-Darwin-arm64.tar.gz -o .lab/lima.tgz
      echo "4c6e20510b456a4e380500096ecce72c18d0ce98548064dc8089797de2290fdc  .lab/lima.tgz" | shasum -a 256 -c -
      tar -xzf .lab/lima.tgz -C .lab
    fi
    if [[ ! -d "$LIMA_HOME/prove" ]]; then
      "$lima" create --name=prove --tty=false lab/vm.yaml
    fi
    "$lima" start --tty=false prove
    "$lima" shell --workdir=/tmp prove bash -s -- env-up < lab/up.sh
    ;;
  fault)
    if [[ ${NAME-} != paymentFailure ]]; then
      echo "Denied. Use make fault NAME=paymentFailure" >&2
      exit 2
    fi
    mkdir -p results
    "$lima" shell --workdir=/opt/prove prove /opt/prove/python/bin/python - paymentFailure \
      < lab/fault.py | tee -a results/paymentFailure.jsonl
    ;;
  inject|reset)
    case "${2-}" in
      paymentFailure|paymentUnreachable|adFailure|cartFailure|productCatalogFailure) ;;
      *) echo "Denied unknown scenario" >&2; exit 2 ;;
    esac
    "$lima" shell --workdir=/opt/prove prove /opt/prove/python/bin/python - "$1" "$2" < lab/fault.py
    ;;
  scenario|scenario-reset)
    case " $scenarios " in
      *" ${2:-none} "*) ;;
      *) echo "Denied unknown scenario" >&2; exit 2 ;;
    esac
    "$lima" shell --workdir=/opt/prove prove /opt/prove/python/bin/python - "$1" \
      "$(base64 < "scenarios/$2.yaml" | tr -d '\n')" < lab/fault.py
    ;;
  act)  # one approved action, called only by gate.py through lab/actions.py
    case "${2-}" in
      canary-start|canary-stop|rollback|restart|scale) allowed="$services" ;;
      disable) allowed="$flags" ;;
      *) echo "Denied unknown action" >&2; exit 2 ;;
    esac
    case " $allowed " in
      *" ${3:-none} "*) ;;
      *) echo "Denied unknown target" >&2; exit 2 ;;
    esac
    "$lima" shell --workdir=/opt/prove prove /opt/prove/python/bin/python - act "$2" "$3" < lab/fault.py
    ;;
  env-down)
    if [[ -d "$LIMA_HOME/prove" ]]; then
      "$lima" stop prove
      "$lima" delete --force prove
    fi
    ;;
  *) echo "Denied unknown action" >&2; exit 2 ;;
esac
