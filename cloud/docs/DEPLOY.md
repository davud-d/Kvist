# Deploying Kvist Cloud

*(Русская версия: [DEPLOY.ru.md](DEPLOY.ru.md))*

One Debian 12 server: nginx in front, the control server (one process) behind it, PostgreSQL 15. Backups go to a
second machine, see [BACKUP.md](BACKUP.md).

Customers' machines are KVM virtual machines on the same server (see "Customer machines" below), so one server is
the whole product: sign-in, payments (or hand-granted access while billing is off), machines, backups.

## Layout on the server

```
/opt/kvist-cloud/releases/<id>/   one folder per deploy (the code, its own .venv, vendor/)
/opt/kvist-cloud/current          a link to the live release; switching is one atomic link change
/etc/kvist-cloud/cloud.env        all settings and secrets (0640 root:kvist-cloud)
/var/lib/kvist-cloud              data dir (exports), written by the service only
```

`vendor/` holds the five tiny core files the server imports (`deploy/kernel-files.txt`); the repository does not
need to be on the server.

## First time

```bash
# PostgreSQL and a database
sudo apt install postgresql nginx python3-venv rsync curl
sudo -u postgres createuser kvist_cloud --pwprompt
sudo -u postgres createdb -O kvist_cloud kvist_cloud

# the service user and folders
sudo adduser --system --group --home /var/lib/kvist-cloud kvist-cloud
sudo install -d -o kvist-cloud -g kvist-cloud /var/lib/kvist-cloud
sudo install -d /opt/kvist-cloud/releases /etc/kvist-cloud

# settings: fresh secrets, then fill in the rest (it lists what)
sudo scripts/gen-secrets.sh /etc/kvist-cloud/cloud.env
sudoedit /etc/kvist-cloud/cloud.env
```

Save `KVIST_CLOUD_MASTER_KEY` from that file in a password manager and on paper, **not** on the server's backups.
Fill in `PUBLIC_URL`, `DATABASE_URL` (`postgresql+psycopg://…`), `KVIST_CLOUD_DATA_DIR`, `GITHUB_CLIENT_ID/SECRET`
(callback `<PUBLIC_URL>/auth/github/callback`), `ADMIN_GITHUB_LOGINS`, the Platega values or `BILLING_ENABLED=false`.
`CHATGPT_SIGNIN` stays off (the default): "Sign in with ChatGPT" would send many customers' plans from this server's
one address, which OpenAI's abuse protection looks for, and it is the customers' accounts that get banned. Turn it on
only after OpenAI has agreed; while off, the provider is not offered and its routes answer 503.

Debian 13 works too (PostgreSQL 17 instead of 15; see the version note in [BACKUP.md](BACKUP.md)). If Cloudflare is
in front and the host's nginx already has an Origin certificate, use `deploy/nginx/kvist-cloud-cloudflare.conf` in place
of `kvist-cloud.conf` (no certbot; read its header for the 100 MB upload limit of the proxy).

Install the service and nginx (replace `cloud.example.org`, issue the certificate):

```bash
sudo cp deploy/systemd/kvist-cloud.service /etc/systemd/system/ && sudo systemctl daemon-reload
sudo sed 's/cloud.example.org/<your-name>/g' deploy/nginx/kvist-cloud.conf | sudo tee /etc/nginx/conf.d/kvist-cloud.conf
sudo certbot --nginx -d <your-name>      # or your own certificate
sudo systemctl enable kvist-cloud
```

Set up backups before the first deploy ([BACKUP.md](BACKUP.md)): a deploy refuses to migrate without a fresh dump.

## Every deploy

On your computer:

```bash
scripts/deploy.sh user@server
```

**When only the frontends changed** since the revision the server runs (everything in `cloud/frontend`, `cloud/mobile`,
`cloud/workspace`, or outside what the server and the guests run, such as the phone apps' native code), it uploads
just the built frontend into the live release and runs `activate_frontend.sh`: the old frontend is swapped for the
new one, the service restarts (the phone page is read at start), and if `/healthz` does not answer the old frontend
goes back. No venv, no backup, no migration, no guest image: seconds. Any other change, or `deploy.sh --full`, makes
a full release:

It builds the frontend, copies the tree into a new release (nothing is pushed to any git remote), and runs
`activate_release.sh` on the server, which, in this order:

1. installs the release into its own venv and **checks the configuration** (`python -m kvist_cloud.prodcheck`):
   https, PostgreSQL, a real provider, sign-in configured, an admin, no development flags, a valid master key;
2. takes a database backup (refuses without backup settings; `KVIST_SKIP_BACKUP=1` overrides, knowingly);
3. migrates the database;
4. switches the `current` link and restarts the service, then waits up to 60 s for `/healthz`;
5. **if it does not come up, switches back to the previous release** and exits non-zero;
6. runs `python -m kvist_cloud.integrity` (schema at head, the ledger's append-only guard, signs and references in
   the ledger, paid checkouts that granted nothing, duplicate machines) and keeps the last 5 releases.

Because the old release keeps running against the migrated database during a rollback, **a migration must stay
compatible with the release before it**: add columns first, remove them a release later.

Afterwards, from anywhere: `scripts/smoke_prod.sh https://<your-name>`. It looks from outside: HTTPS and
certificate, `/healthz`, security headers, no `/docs`, anonymous `/api/me` and `/admin` refused, the sign-in going
to GitHub (not to a development login), and the runners' WebSocket path getting through the proxy.

## Customer machines (`MACHINE_PROVIDER=libvirt`)

Each customer's machine is a KVM virtual machine on the server itself (Debian 12 guest, one per account). The server
needs `/dev/kvm`: bare metal, or a VPS with nested virtualization. Set `MACHINE_PROVIDER=libvirt` in `cloud.env`.

- **Your computer** needs podman or docker: `deploy.sh` builds the guest's wheels (kvist, kvist-runner and all
  dependencies) in a Debian 12 container, because the guest's Python is 3.11, whatever the host's is. They are cached
  while the sources are unchanged and land in `/opt/kvist-cloud/wheels`, owned by root.
- **On every deploy** `activate_release.sh` runs `scripts/install_vm_host.sh`: installs KVM/libvirt/nftables, copies
  the two root-side scripts into `/usr/local/lib/kvist-vm/`, loads the network rules and starts the helper socket.
- **The server stays unprivileged.** It asks a small root helper (`vm_ctl.py`) over `/run/kvist-vm.sock`, which only
  the server's user can open; the helper validates every field and can only touch domains named `kvist-<number>`.
  `setup_vm.sh` makes the VM; the runner inside dials out to the gateway with its own token, nothing connects in
  (no ssh, no open port).
- **Isolation** (`deploy/vm-firewall.nft`): a VM cannot reach another VM, the host's own services, private ranges or
  the provider's metadata address, only the internet. The network (`deploy/vm-network.xml`) has libvirt's DNS off:
  a host that already runs a DNS server cannot share port 53 with it, and guests get public resolvers by DHCP.
- **The first boot takes minutes**: the guest installs its packages (a browser, a virtual screen, build tools). The
  server waits up to 20 minutes for a new machine to dial in, 3 for a later wake.
- **Ceilings** are the largest plan (4 vCPU, 8 GB, 150 GB), checked again by `setup_vm.sh`, which also refuses when
  the host would be left with less than 2 GB of memory or 20 GB of disk.

## Adding a KVM worker

Deploy this release to the control server first with `MACHINE_PROVIDER=libvirt`. It keeps serving the website,
database and gateway. From the repository root on your computer, run the following command for each new host.

```bash
cloud/scripts/add_worker.sh worker02 kvcloud
```

The first argument is the new host's SSH alias. The second is the control server alias (default `kvcloud`).
Both hosts must already be trusted by SSH and allow non-interactive SSH and `sudo -n`. Use a dedicated Debian 12/13
x86-64 host with /dev/kvm, an Ed25519 host key, internet access and no existing workloads. The installer manages
the default libvirt network, firewall, guest images and wheel directory. The control server must reach the worker
directly on the HostName and Port resolved by `ssh -G`. A jump host on your computer alone is insufficient.

The script copies the live VM tools and wheels, builds the guest image and tests the helper through a dedicated
SSH key restricted to its socket. Registration is automatic after that check. Repeat with the same alias after
updating the VM tools or wheels. Keep aliases stable and securely back up `/etc/kvist-cloud/workers` separately.
The database backup does not include the keys or VM disks.

Placement uses the lowest projected maximum utilization of CPU, RAM and disk. Sleeping machines retain reservations.
One vCPU counts as one logical CPU. Hosts reserve 2 GiB RAM and 20 GiB disk outside the VM budget.
For example, 50 Start machines alone reserve 100 vCPUs, 200 GiB RAM and 1000 GiB disk.
If no host fits, creation fails without starting another machine. An unreachable worker is skipped before creation.
After dispatch, an ambiguous result stays pinned to the selected host. Check its domain and disk before resetting.
Adding a worker alone leaves existing VMs in place. The control server remains a single instance.

## Automatic live migration (opt-in)

Deploy schema 0029, the backend and runner, then refresh every worker with `add_worker.sh`. Test with a disposable
VM and a continuous task first. Use compatible CPUs, QEMU and libvirt on both hosts. Each needs an active directory
pool called `default` at `/var/lib/libvirt/images` on **local** storage. Leave room for the entire writable disk.
Set up mutually authenticated libvirt TLS between trusted hypervisors, QEMU migration TLS and a private migration
network. Verify `virsh -c qemu+tls://east.example/system hostname` from each source as root in both directions.
Follow [libvirt migration](https://libvirt.org/migration.html) and [virsh](https://libvirt.org/manpages/virsh.html).

Provision a libvirt network called `kvist-roaming` with bridge forwarding on each participating host. It needs
the same isolated guest segment, DHCP and upstream gateway preserving active connections across a MAC move.
Enforce tenant, host, metadata and private-network isolation on this network before enabling it. The stock
virbr0 firewall and per-host NAT cannot provide these guarantees on an external bridge.
Existing guests on `default` are skipped. Move their network during planned maintenance before enrolling them.

On every participating machine, install the same root-owned `/etc/kvist-cloud/migration.json`
(mode 0640, group kvist-cloud), control server last. Map aliases to the exact names returned by `virsh hostname`.
The control host uses `@local`. New guests on configured hosts use the roaming network.

```json
{"@local":"home.example","east":"east.example"}
```

Every 30 seconds, a one-minute load average per logical CPU of at least 0.90 or exhausted free RAM above
the host reserve triggers selection. A destination must be below 0.60 and fit the VM. One move runs at a time
with ten minutes between attempts for a VM. Disk and RAM copy while the guest runs. The target pause is 500 ms.
After 15 minutes a stalled copy is asked to abort. A runner round trip over five seconds or lost contact pauses
future moves until backend restart. Sampled latency is logged and is not a hard bound on user-visible downtime.

If the outcome is unknown, both hosts stay reserved. Check the domain UUID, state, active jobs and storage on
both hosts. Never start a second copy. A confirmed move is reconciled on the next sweep. An ambiguous failure
requires operator review of `migration_ref` and `migration_uuid` before releasing the reservation. Inspect any
partial disk and credential-bearing seed ISO on the destination before retrying. Keep them private. Do not roll
back to a backend without migration support while a move is pending.

## Built-in models: the keys

One OpenRouter key, pasted at `/admin` (Model vendors), serves every built-in model and puts all the other paid models of
OpenRouter's list on sale (about three hundred). A vendor's own key is optional:

- the vendor is asked first; what it does not take (429, an outage, a refused key, an empty balance, its monthly cap)
  goes to OpenRouter in the same call, and the vendor is left alone for 30 seconds (10 minutes for a key or a balance);
- people's personal API keys (`kvk_`) and Remote machines use the vendors' own keys only: OpenRouter's terms (7.4)
  forbid reselling API access;
- OpenRouter is asked for hosts that keep no data and never charge above our price; for our DeepSeek also no 4-bit copies.

The list is read once an hour (`llm_openrouter.py`) and the coefficients are counted from its prices. Left out: free models,
`:batch`, routers and `~latest` aliases, models that answer with pictures, video or sound, and those with a context under
64 thousand tokens. A price that jumped more than three times, or a new model over five times cheaper than its relatives,
waits for three days without a change; `/admin` names those. Our own models never get cheaper than `llm_models.json` says.
The last good list is kept in `openrouter_models.json` in the data directory. In OpenRouter's privacy settings switch off the
providers that train on prompts: then the list has only the models that can really answer. A closed model whose vendor has
no list of countries in `regions.json` is closed where Anthropic is.

`KVIST_CLOUD_LLM_VENDOR_MONTHLY_CAPS=openrouter=25,anthropic=400` limits what we spend at each in a calendar month (USD).

## Built-in models: `KVIST_CLOUD_LLM_TASK_NETWORKS`

A customer's task reaches the vendors only through `/gateway/llm`, and the gateway honours a task's token only from
the networks listed in `KVIST_CLOUD_LLM_TASK_NETWORKS` (comma-separated CIDR blocks; one bad entry stops the
start). The default is the private ranges plus loopback, which is right for a server that runs its own VMs behind a
reverse proxy on the same machine and wrong for a public one: the gateway sees the address the request arrived from,
and a VM that is NATed behind a worker host arrives from that host's public egress address.

1. On every host that runs customer VMs (the server itself and each added worker), find the address VMs go out
   from: `ip -4 route get 1.1.1.1` shows the interface, and `curl -4 https://ifconfig.me` run in a VM (or on the
   host, when the NAT uses the host's own address) shows the public one.
2. List them as `/32` blocks (or the provider's range): `KVIST_CLOUD_LLM_TASK_NETWORKS=203.0.113.7/32,198.51.100.9/32`,
   then restart. Behind a proxy that rewrites the peer (nginx on another host), list the proxy instead; only the
   socket peer counts, never a forwarding header.
3. Add a worker host's address when you add the host. A VM on an unlisted network gets a refusal, and its task
   cannot use the built-in models.

At start the server logs a WARNING when a built-in vendor key is set, `PUBLIC_URL` is not loopback and the variable
is still the default. (A key pasted later in the admin panel cannot be seen at start: set the variable first.)

## Rotating the master key

```bash
sudo /opt/kvist-cloud/current/scripts/rotate_master_key.sh start    # backup, new key in front, re-encrypt, restart
# check the site, save the NEW key off the server
sudo /opt/kvist-cloud/current/scripts/rotate_master_key.sh finish   # drop the old key
```

**Keep the old key offline for as long as backups older than the rotation exist** (6 months by default): they hold
secrets encrypted with it.

## Things to know

- **One worker only.** The runners' gateway, the event hub and the screen frames live in the process's memory; the
  unit runs `--workers 1`. More than one server process would split runners from browsers.
- **A restart drops open sockets**; runners and browsers reconnect by themselves, but a deploy during a task is
  visible. Deploy when it is quiet.
- **`python-multipart` is a hard dependency** (file uploads). `backend/pyproject.toml` lists it and every install goes
  through it (`activate_release.sh`, `dev.sh`, CI), and `activate_release.sh` refuses a release venv that cannot import
  it. A venv made before it was added (a hand-made one, the shared development one) must be reinstalled:
  `pip install -e "cloud/backend[dev]"`.
- **Machine keys of Remote are derived from `KVIST_CLOUD_SESSION_SECRET`** (`llm_auth._machine_key_raw`): nothing is
  stored. Rotating that secret changes every key, so built-in models on every Remote machine answer 401 until the
  machine reconnects (the person presses Connect again, which issues a new key). Rotate it knowingly, outside a busy hour.
- **`pip install` reaches PyPI** on the server during a deploy and nothing pins the dependency versions yet.
- **Tested** in a Debian 12 container against PostgreSQL 15 with `systemctl` replaced by a stand-in (first deploy,
  backup before migration, smoke, key rotation, rollback of a release that cannot start, release pruning) and the
  nginx file through `nginx -t` plus a real WebSocket handshake; then on a real Debian 13 server with real systemd:
  `deploy.sh` over ssh and rsync, the backup timers and a restore test on the second host, and the VM provider with
  two live guests (first boot and runner dial-in, sleep, wake, delete; the isolation rules, probed from inside the
  guests). **Not tested:** certbot, a task run on a customer machine with a real model key, many VMs at once.
