#!/usr/bin/env bash
# From the operator's computer: add_worker.sh WORKER_ALIAS [CONTROL_ALIAS]
# Both SSH aliases must already be trusted. The worker is a dedicated Debian KVM host.
set -Eeuo pipefail
die() { echo "$1 / $2" >&2; exit 1; }
[[ $# -ge 1 && $# -le 2 ]] || die "Usage: add_worker.sh WORKER [CONTROL]" "Запуск: add_worker.sh УЗЕЛ [ЦЕНТР]"
worker=$1
control=${2:-kvcloud}
for alias in "$worker" "$control"; do
    [[ $alias =~ ^[a-zA-Z0-9][a-zA-Z0-9_.-]{0,62}$ ]] || die "Invalid SSH alias" "Неверный SSH-алиас"
done
[[ $worker != "$control" ]] || die "Use a separate worker" "Нужен отдельный сервер"
connect() { ssh -T -o BatchMode=yes -o StrictHostKeyChecking=yes "$@"; }

settings=$(ssh -G "$worker")
address=$(awk '$1=="hostname" {print $2; exit}' <<<"$settings")
port=$(awk '$1=="port" {print $2; exit}' <<<"$settings")
[[ $address =~ ^[a-zA-Z0-9:][a-zA-Z0-9.:-]*$ && $port =~ ^[0-9]{1,5}$ ]] ||
    die "Invalid endpoint" "Неверный адрес узла"
echo "Checking $worker and $control / Проверка серверов"
host_key=$(connect "$worker" 'sudo -n bash -se' <<'REMOTE'
set -eu
test -c /dev/kvm && test "$(uname -m)" = x86_64 || exit 1
test ! -e /etc/kvist-cloud/cloud.env
test ! -e /opt/kvist-cloud/current
grep -Eq '^VERSION_ID="?(12|13)"?$' /etc/os-release
grep -qx ID=debian /etc/os-release
if id kvist-cloud >/dev/null 2>&1; then test -f /etc/kvist-cloud/worker.pub; fi
cut -d' ' -f1,2 /etc/ssh/ssh_host_ed25519_key.pub
REMOTE
)
[[ $host_key =~ ^ssh-ed25519\ [a-zA-Z0-9+/=]+$ ]] || die "Invalid host key" "Неверный ключ сервера"

public=$(connect "$control" "sudo -n bash -se -- $worker" <<'REMOTE'
set -eu
test -f /opt/kvist-cloud/current/backend/kvist_cloud/providers/fleet.py
grep -qx MACHINE_PROVIDER=libvirt /etc/kvist-cloud/cloud.env
test -S /run/kvist-vm.sock
install -d -m 0750 -g kvist-cloud /etc/kvist-cloud/workers
cd /etc/kvist-cloud/workers
if [ ! -f "$1.key" ]; then
    ssh-keygen -q -t ed25519 -N '' -C "kvist-$1" -f "$1.key"
fi
chown kvist-cloud:kvist-cloud "$1.key"
chmod 0400 "$1.key"
cut -d' ' -f1,2 "$1.key.pub"
REMOTE
)
[[ $public =~ ^ssh-ed25519\ [a-zA-Z0-9+/=]+$ ]] || die "Invalid public key" "Неверный открытый ключ"
pin=$(cut -d' ' -f2 <<<"$host_key")
connect "$control" "sudo -n bash -se -- $worker $pin" <<'REMOTE'
set -eu
cd /etc/kvist-cloud/workers
for stored in *.known; do
    [ -f "$stored" ] || continue
    if [ "$stored" = "$1.known" ]; then
        grep -Fxq "worker ssh-ed25519 $2" "$stored" || exit 1
    elif grep -Fxq "worker ssh-ed25519 $2" "$stored"; then
        echo "Already registered / Уже зарегистрирован: $stored" >&2
        exit 1
    fi
done
REMOTE

echo "Copying live guest packages / Копирование пакетов виртуальных машин"
stage=$(connect "$worker" 'sudo -n mktemp -d /var/tmp/kvist-worker.XXXXXXXX')
[[ $stage =~ ^/var/tmp/kvist-worker\.[a-zA-Z0-9]{8}$ ]] || exit 1
cleanup() { connect "$worker" "sudo -n rm -rf -- $stage"; }
trap cleanup EXIT
# The worker receives only the VM recipe, isolation rules and wheels. No control database or cloud.env.
connect "$control" 'sudo -n tar -cf - -C /opt/kvist-cloud/current scripts/install_vm_host.sh backend/kvist_cloud/scripts/vm_ctl.py backend/kvist_cloud/scripts/setup_vm.sh deploy/vm-firewall.nft deploy/vm-network.xml deploy/systemd/kvist-vm.socket deploy/systemd/kvist-vm@.service deploy/systemd/kvist-vm-firewall.service -C /opt/kvist-cloud wheels' |
    connect "$worker" "sudo -n tar --no-same-owner -xf - -C $stage"

connect "$worker" "sudo -n bash -se -- $stage $public" <<'REMOTE'
set -eu
cd "$1"
install -d -m 755 /etc/kvist-cloud
if [ -f /etc/kvist-cloud/worker.pub ]; then
    grep -Fxq "$2 $3" /etc/kvist-cloud/worker.pub || exit 1
else
    ! id kvist-cloud >/dev/null 2>&1 || exit 1
    printf '%s %s\n' "$2" "$3" > /etc/kvist-cloud/worker.pub
fi
export DEBIAN_FRONTEND=noninteractive
apt-get update -qq
apt-get install -y -qq python3 curl ca-certificates rsync socat openssh-client
if ! id kvist-cloud >/dev/null 2>&1; then
    useradd --system --user-group --home-dir /var/lib/kvist-worker --shell /bin/sh kvist-cloud
fi
test "$(getent passwd kvist-cloud | cut -d: -f6)" = /var/lib/kvist-worker
install -d -m 755 /var/lib/kvist-worker /var/lib/kvist-worker/.ssh /opt/kvist-cloud/wheels
rsync -a --delete --chown=root:root wheels/ /opt/kvist-cloud/wheels/
bash scripts/install_vm_host.sh
printf 'restrict,command="/usr/bin/socat - UNIX-CONNECT:/run/kvist-vm.sock" %s %s\n' "$2" "$3" > /var/lib/kvist-worker/.ssh/authorized_keys
chmod 644 /var/lib/kvist-worker/.ssh/authorized_keys
REMOTE

connect "$control" "sudo -n bash -se -- $worker $address $port $pin" <<'REMOTE'
set -eu
cd /etc/kvist-cloud/workers
printf 'worker ssh-ed25519 %s\n' "$4" > "$1.known"
cat > "$1.pending" <<CONFIG
Host worker
    HostName $2
    Port $3
    User kvist-cloud
    IdentityFile $PWD/$1.key
    IdentitiesOnly yes
    BatchMode yes
    StrictHostKeyChecking yes
    HostKeyAlias worker
    UserKnownHostsFile $PWD/$1.known
    GlobalKnownHostsFile /dev/null
    UpdateHostKeys no
    ConnectTimeout 5
    ClearAllForwardings yes
CONFIG
chmod 644 "$1.pending" "$1.known"
# Keep stdin open until the socket has replied, just like the backend.
python3 - "$PWD/$1.pending" <<'PY'
import json, subprocess, sys
with subprocess.Popen(["sudo", "-n", "-u", "kvist-cloud", "timeout", "20", "ssh", "-T", "-F",
                       sys.argv[1], "worker", "vm"], stdin=subprocess.PIPE, stdout=subprocess.PIPE) as proc:
    proc.stdin.write(b'{"op":"capacity"}\n')
    proc.stdin.flush()
    result = json.loads(proc.stdout.readline())
    if not result.get("ok") or len(json.loads(result["state"])) != 5:
        sys.exit("VM probe failed / Ошибка проверки узла")
    print("CPU, RAM, disk, free RAM, free disk (GiB) / ЦП, ОЗУ, диск, свободно ОЗУ и диска", result["state"])
PY
mv -f "$1.pending" "$1.ssh"
REMOTE
echo "Worker registered / Узел подключён: $worker"
