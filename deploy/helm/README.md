# Checkmk server on Kubernetes

This chart operates one persistent Checkmk Community site. It uses the official
container image and the image's existing entrypoint hooks. It does not rebuild
Checkmk or replace the repository's container image pipeline.

The tested baseline is `checkmk/check-mk-raw:2.4.0p42`. Kubernetes hosting is not
an officially supported Checkmk installation method. A single replica and PVC
provide persistence, not high availability. Plan downtime for updates, restores
and node maintenance.

## Installation

Use Python 3.11 or newer, Helm 3, kubectl and Bash with a working Kubernetes
context. The operator needs permission to manage the release's namespace,
Secrets and workloads. Kubernetes monitoring additionally creates a read-only
ClusterRole and ClusterRoleBinding. A default StorageClass or existing PVC is
required; the chart does not install a storage provisioner or create hostPath
volumes.

For an internal installation with generated credentials:

```bash
./deploy/helm/deploy.sh
```

For a production configuration, copy `production.example.yaml`, replace its
host, IngressClass, TLS Secret and resource sizes, then run:

```bash
./deploy/helm/deploy.sh --production --values /path/to/checkmk.yaml
```

The Ingress controller and `kubernetes.io/tls` Secret must already exist. The
installer verifies these prerequisites; it does not install a controller or
request certificates for an invented domain. Configure HTTPS redirection and
certificate renewal in the controller's existing deployment. The NetworkPolicy
allows HTTP from its configured controller namespace and this Helm release's
pods. The CNI must enforce NetworkPolicy. Outbound traffic remains available
for Kubernetes API access and monitoring other systems.

The installer renders and validates the chart before applying it, generates an
admin Secret only when missing, and waits for the server to become ready.
Existing installations keep their credentials and configuration. If an existing
site's admin Secret is missing, deployment stops; restore its actual credentials
before deploying again. Changing an installed site name or PVC is rejected;
migrate to a separate release instead.
To use a Secret you manage independently, set `admin.existingSecret` in your
values file or pass `--admin-secret NAME`. It must
contain key `password`, unless `admin.secretKey` is overridden.

The generated Secret is named `RELEASE-admin`; the default release and namespace
are both `checkmk`. Log in as `cmkadmin`. Read the initial password with:

```bash
kubectl -n checkmk get secret checkmk-admin -o jsonpath='{.data.password}' | base64 --decode
```

Changing this Secret alone does not change the password of an existing site.
After changing the password in Checkmk, update the Secret before running
inventory synchronization. The image's first-start log can contain the initial
password; protect pod logs accordingly.

Without Ingress, access the internal Service with:

```bash
kubectl -n checkmk port-forward service/checkmk-server 5000:5000
```

Open <http://localhost:5000/cmk/>. Helm's installation notes also show the URL
for the configured site name and Ingress host.

## Operating the release

All commands use the current kubeconfig and accept `--namespace` and `--release`:

```bash
./deploy/helm/checkmk.sh status
./deploy/helm/checkmk.sh sync
./deploy/helm/checkmk.sh backup --output /mnt/remote-backups/checkmk-2026-12-03
```

Backups use native `omd backup`, including the RRD journal. The compressed archive
streams to the operator's filesystem, outside the pod and PVC. Each backup has
its own directory containing `site.tar.gz`, a SHA-256 checksum, the exact image
reference, site name and effective Helm values. Existing backup directories are
never overwritten. Partial exports keep their `.partial` suffix and cannot be
used by the restore command.

Store these directories on separate storage, not merely another directory on
the Kubernetes node. Backups contain sensitive site data and are not encrypted
by this CLI. Use the existing encrypted backup/storage process, restrict access,
schedule the backup command with your scheduler, retain recovery points and
alert on failed runs. External Secrets and certificate material must also be
recoverable through their existing secret-management process.

The CLI serializes deploy, backup, restore and manual synchronization with a
release-local ConfigMap lock. Inventory and backups also share an in-pod file
lock. A killed operator process can leave `RELEASE-operation` behind. Inspect
and stop any surviving operation before deleting that lock; never remove a
lock simply to run a second operation concurrently.

## Kubernetes inventory

Monitoring uses the existing `agent_kube` and Checkmk REST API. Its
ServiceAccount cannot read Secrets or modify Kubernetes objects. The agent
reads its projected token on each invocation and verifies the API certificate
against the mounted cluster CA.

The first installation imports cluster, node, namespace, workload and active
pod hosts, then discovers their services. Ordinary Helm upgrades do not activate
Checkmk configuration changes. Request synchronization explicitly with `sync`
or `deploy.sh --sync`.

`monitoring.inventory.enabled` enables periodic synchronization through the
image's existing root cron service. The production example runs it every five
minutes. Synchronization refuses to proceed when pending Checkmk changes exist,
including changes by `cmkadmin`. Resolve those changes in Setup first. Failures
appear in `var/log/kubernetes-inventory.log` in the site. Monitor this log and
the Kubernetes cluster host's services through your existing alerting process.

The inventory tracks only hosts it creates. With `pruneAfterHours` greater than
zero, tracked hosts absent from the Kubernetes API for that period are removed
only while their management label remains intact. Hosts that existed before
this inventory was enabled are not adopted or deleted. Corrupt tracking data
stops pruning. Set `pruneAfterHours: 0` to disable removal. Terminal pods are
excluded by default; set `includeTerminalPods: true` to import them as well.

No node CPU/memory collector is installed by this server chart. Deploy the
existing supported Kubernetes collector chart when those metrics are needed.
`--no-monitoring` disables token mounting and cluster permissions. It does not
delete existing Checkmk configuration.

## Updates and recovery

Use explicit release tags or `image.digest`. Production mode rejects moving
`latest` and daily tags. Continue to build custom images with the existing
`buildscripts/scripts/build_cmk_container.py` pipeline, then pass the resulting
repository and tag/digest through Helm values.

Image changes require both explicit upgrade intent and a new backup destination:

```bash
./deploy/helm/deploy.sh --production --values /path/to/checkmk.yaml \
  --upgrade --backup-dir /mnt/remote-backups/before-update \
  -- --set image.tag=2.4.0p42
```

Replace the example tag with the intended supported version. The backup must
finish and validate before Helm can change the image. Follow Checkmk's supported
version sequence and rehearse the update against a restored copy. Do not skip
major releases or downgrade a migrated PVC using Helm rollback. There is no
automatic rollback after site migration.

Restore into a freshly provisioned release/PVC using the backup's exact image
and site name. `--skip-bootstrap` prepares the site without importing a new
inventory. Keep the recovered admin credential available in the target Secret.
Then restore, explicitly allowing replacement of the target site's contents:

```bash
./deploy/helm/checkmk.sh restore --namespace recovery \
  --from /mnt/remote-backups/checkmk-2026-12-03 \
  --safety-backup /mnt/remote-backups/recovery-before-restore --replace
```

The restore command verifies the archive checksum and image/site identity and
backs up the target before replacing anything. It stops the server pod, attaches
only its persistent site storage to an isolated maintenance pod and runs native
`omd restore --reuse` as the site user. The Kubernetes-managed runtime volume
is deliberately absent, so OMD neither needs to unmount it nor gains host
mount privileges. After restoration, the maintenance pod is removed and the
normal server is started and checked for readiness.

Failed restores leave the maintenance pod and stopped server available for
inspection. The log is `/omd/sites/.checkmk-restore.log` on the persistent
volume. Retry the same restore command with a new safety-backup destination;
it recognizes the existing recovery pod and preserves a backup before trying
again. The maintenance pod never matches the server Service selector. A fresh
recovery release is preferable to reusing a migrated volume.

Helm deployment failures remain visible for diagnosis. If a corrected StatefulSet
cannot replace an already failed pod, delete only that failed server pod after
applying the correction; Kubernetes then starts the corrected revision. Inspect
pod logs, events and site status before returning traffic to the release.

## Resources and storage

The default pod requests 1 GiB RAM and has a 3 GiB limit. The production example
starts at a 2 GiB request and 4 GiB limit; size these for your actual workload.
Nagios runs at most two checks concurrently by default. Increase
`core.maxConcurrentChecks` and memory together after measuring the workload.

The container needs root and normal setuid/setgid behavior for the existing
site and crontab tools. It runs without privileged mode, host networking, host
PID access or a container runtime socket. Seccomp uses `RuntimeDefault`.
`allowPrivilegeEscalation=false` and a read-only root filesystem are incompatible
with the tested image. Do not claim compatibility with Restricted Pod Security.

Site data lives at `/omd/sites` on a PVC. Runtime `tmp` files use a bounded
memory-backed volume. The chart retains its PVC on Helm uninstall; externally
managed claims remain external. Keep backups before changing storage. For
reinstallation, select a retained claim with `persistence.existingClaim`.

An optional `disruptionBudget.enabled` prevents voluntary eviction of the sole
server. It does not provide failover and can block a single-node drain. Configure
storage topology, node placement, resource alerts and maintenance procedures
for the actual cluster. `imagePullSecrets`, `nodeSelector`, `tolerations` and
`affinity` are exposed for existing cluster policies.

## Build and verification

Run the same local checks used by the chart's Jenkins entrypoint:

```bash
./deploy/helm/verify.sh
```

Bazel checks formatting, lints, type-checks, tests and packages the chart as
`bazel-bin/deploy/helm/checkmk-0.2.0.tgz`. Helm is pinned for the Linux x86_64 test
environment. GitHub PR checks and the equivalent Make/shell entrypoints run
chart tests and packaging. `build-cmk-helm.groovy` follows existing Jenkins
`main()`, `inside_container`, stage and artifact-archiving conventions. It does
not publish a registry or change the existing Docker image build/release jobs.

After installing a release, run:

```bash
./deploy/helm/smoke.sh checkmk checkmk
```

This verifies Service access, replaces the server pod, checks persistent data
and tests Service access again. The test pod uses different labels from the
server, so the Service cannot accidentally route traffic to it. Its logs remain
available until the next test replaces it.

For a repeatable restore exercise, provision a separate target release with the
source's image/site name and recovered credentials, then run:

```bash
./deploy/helm/recovery-test.sh checkmk recovery checkmk /mnt/remote-backups/dr-exercise
```

This backs up both sites, replaces the target, compares REST host inventories
and runs the Helm Service test. Use an isolated target; never point the command
at an unrelated existing site. No external storage, Ingress controller or image
registry is created by the exercise.

A successful smoke test does not certify capacity, availability, disaster
recovery or every Checkmk upgrade. Rehearse restore and the intended version
change in the target environment before adopting a release for production.
