set -euo pipefail
[[ ${1-} == env-up && ( $(hostname) == lima-prove || $(hostname) == prove-azure ) ]] || exit 2
case "$(uname -m)" in
    aarch64)
        cpu=aarch64 arch=arm64
        docker_sha=9e4f82996ab790724094475ebed33a736434bfe5d45231b676fef22ffb80044d
        kind_sha=7ea2de9d2d190022ed4a8a4e3ac0636c8a455e460b9a13ccf19f15d07f4f00eb
        kubectl_sha=00b182d103a8a73da7a4d11e7526d0543dcf352f06cc63a1fde25ce9243f49a0
        helm_sha=440cf7add0aee27ebc93fada965523c1dc2e0ab340d4348da2215737fc0d76ad
        uv_sha=f8e23ec786b18660ade6b033b6191b7e9c283c872eeb8c4531d56a873decf160 ;;
    x86_64)
        cpu=x86_64 arch=amd64
        docker_sha=ea90cfd12e1eeb12aa1c971741adb8bd4ed88e2a574eaac13f5029a1dbc6300d
        kind_sha=517ab7fc89ddeed5fa65abf71530d90648d9638ef0c4cde22c2c11f8097b8889
        kubectl_sha=cfda68cba5848bc3b6c6135ae2f20ba2c78de20059f68789c090166d6abc3e2c
        helm_sha=a7f81ce08007091b86d8bd696eb4d86b8d0f2e1b9f6c714be62f82f96a594496
        uv_sha=c2def3db178ade63933fa15ffc96e882c196ce53e06173dcee05b36c5f6f68f5 ;;
    *) echo "Unsupported CPU" >&2; exit 2 ;;
esac
sudo mkdir -p /opt/prove
sudo chown "$(id -u):$(id -g)" /opt/prove
cd /opt/prove
fetch() {
    if [[ ! -s $1 ]]; then
        curl -fsSL --retry 3 "$2" -o "$1.part"
        mv "$1.part" "$1"
    fi
    echo "$3  $1" | sha256sum -c -
}
if [[ ! -x /usr/local/bin/dockerd ]]; then
    fetch docker.tgz https://download.docker.com/linux/static/stable/$cpu/docker-28.5.2.tgz $docker_sha
    sudo tar xzf docker.tgz -C /usr/local/bin --strip-components=1
fi
if ! sudo docker info >/dev/null 2>&1; then
    sudo systemd-run --unit=prove-docker --property=Delegate=yes /usr/local/bin/dockerd
    for i in {1..30}; do sudo docker info >/dev/null 2>&1 && break; sleep 1; done
    sudo docker version --format "{{.Server.Version}}"
fi

fetch kind-linux https://github.com/kubernetes-sigs/kind/releases/download/v0.30.0/kind-linux-$arch $kind_sha
fetch kubectl https://dl.k8s.io/release/v1.34.0/bin/linux/$arch/kubectl $kubectl_sha
fetch helm.tgz https://get.helm.sh/helm-v3.19.0-linux-$arch.tar.gz $helm_sha
tar xzf helm.tgz --strip-components=1 linux-$arch/helm
sudo install -m755 kind-linux /usr/local/bin/kind
sudo install -m755 kubectl helm /usr/local/bin/
export KUBECONFIG=/opt/prove/kubeconfig
if ! sudo kind get clusters | grep -qx prove; then
    sudo kind create cluster --name prove --kubeconfig "$KUBECONFIG" --wait 180s \
        --image kindest/node:v1.34.0@sha256:7416a61b42b1662ca6ca89f02028ac133a309a2a30ba309614e8ec94d976dc5a
fi
sudo kind get kubeconfig --name prove | sudo tee "$KUBECONFIG" >/dev/null
sudo chown "$(id -u):$(id -g)" "$KUBECONFIG"
chmod 600 "$KUBECONFIG"
test "$(kubectl config current-context)" = kind-prove

fetch demo.tgz https://github.com/open-telemetry/opentelemetry-helm-charts/releases/download/opentelemetry-demo-0.40.10/opentelemetry-demo-0.40.10.tgz 56031427872101cbfce7974156de28c3b3223083d69abc7c4ead6902bc568717
helm template astronomy-shop demo.tgz -n astronomy-shop \
    --set grafana.enabled=false,opensearch.enabled=false \
    --set jaeger.jaeger.resources.limits.memory=2Gi,jaeger.jaeger.resources.requests.memory=600Mi \
    --set 'opentelemetry-collector.config.service.pipelines.logs.exporters={debug}' \
    --set-string 'components.load-generator.envOverrides[0].name=LOCUST_BROWSER_TRAFFIC_ENABLED,components.load-generator.envOverrides[0].value=false' \
    | sed 's/value: "25000"/value: "10000"/' \
    | sed -E 's@image: "?busybox(:latest)?"?$@image: busybox:1.37.0@' > shop.yaml

fetch aiopslab.tgz https://codeload.github.com/microsoft/AIOpsLab/tar.gz/576c3f080c7ae2459a972afd4a2f8d5f01828430 2207eda1eeaf35934e30edcb8a4d59781ae4c16e4b32c86ceb6294016c15ee38
tar xzf aiopslab.tgz --strip-components=1 --wildcards "*/aiopslab/*" "*/poetry.lock"
printf 'k8s_host: kind\ndata_dir: data\n' > aiopslab/config.yml
fetch uv.tgz https://github.com/astral-sh/uv/releases/download/0.9.18/uv-$cpu-unknown-linux-gnu.tar.gz $uv_sha
tar xzf uv.tgz --strip-components=1 uv-$cpu-unknown-linux-gnu/uv
# Use only the injector's dependency tree, constrained by the pinned upstream lock.
python3 - <<'PY' > constraints.txt
import tomllib
for package in tomllib.load(open('poetry.lock', 'rb'))['package']:
    print(package['name'], package['version'], sep='==')
PY
if [[ ! -x python/bin/python ]]; then ./uv venv --python /usr/bin/python3 python; fi
./uv pip install --python python/bin/python -c constraints.txt kubernetes rich pyyaml

kubectl create namespace astronomy-shop --dry-run=client -o yaml | kubectl apply -f -
changes=$(kubectl -n astronomy-shop apply -f shop.yaml)
# flagd copies its config at pod startup. Reload it on a repeat run after injection.
if grep -qx 'configmap/flagd-config configured' <<< "$changes"; then
    kubectl -n astronomy-shop rollout restart deployment/flagd
    kubectl -n astronomy-shop rollout status deployment/flagd --timeout=120s
fi
echo "Waiting for Astronomy Shop deployments..."
kubectl -n astronomy-shop wait --for=condition=Available deployment --all --timeout=15m >/dev/null
kubectl -n astronomy-shop rollout status daemonset/otel-collector-agent --timeout=180s
echo "Astronomy Shop ready on kind-prove"
