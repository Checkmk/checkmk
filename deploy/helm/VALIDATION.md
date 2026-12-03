# Validation record

The following checks ran on 3 December 2026 against the uncommitted chart and
operator scripts. They describe the tested environment, not a support or
availability guarantee.

## Local checks

`verify.sh` passed formatting, Bazel lint, mypy, 39 automated tests and Helm
lint/package generation. The Jenkins script passed the repository's Groovy
formatter/linter. Jenkins itself was not available for a job execution.

The existing `//buildscripts/scripts:unit` suite also passed: 181 tests passed
and one existing image-build test was skipped because `dpkg` was unavailable.
No application code, existing image-build implementation or test-data submodule
was changed. The repository-wide Checkmk test suite was not run.

The tests cover chart rendering, persistent storage, read-only monitoring RBAC,
production configuration requirements, deployment arguments, inventory ownership
and pruning, pending-change protection, backup validation and upgrade guards.

## Cluster exercises

The test environment was a single-node K3s v1.37.2 cluster with approximately
7.2 GiB RAM. Its existing Rancher Docker container hosts Kubernetes. Checkmk
itself runs as a Kubernetes StatefulSet. Existing unrelated workloads were
left in place. The cluster has no default StorageClass, so the exercises used
separate, pre-provisioned PVCs on local storage.

- Installed the official Community image `2.4.0p42` and imported Kubernetes
  inventory through the existing `agent_kube` and public REST API.
- Ran the Helm HTTP test through the Service and replaced the server pod while
  retaining a marker on the site PVC.
- Exported a native OMD backup, validated its archive and SHA-256 checksum, and
  restored it on a separate PVC using the maintenance-pod procedure. The restored
  site passed its Service test and exposed 36 hosts and 345 services through the
  REST API. Twelve pod hosts had discovered services.
- Installed `2.4.0p41` without immediate bootstrap. The scheduled inventory job
  imported 37 Kubernetes objects and the cluster host.
- Updated that isolated release from `2.4.0p41` to `2.4.0p42` through the CLI.
  The mandatory backup recorded the old image, a persistent marker survived,
  OMD reported `2.4.0p42`, and the Helm HTTP test passed.

The small server required sequential exercises. A 2 GiB container limit caused
an OOM during earlier testing; the chart now defaults to 3 GiB and limits Nagios
check concurrency to two. These settings are a starting point for measurement.

## Remaining deployment-specific checks

Production Ingress, TLS and NetworkPolicy configurations were rendered and
validated locally. Public DNS, certificate renewal and CNI traffic enforcement
were not exercised. Off-host backup scheduling and retention require the
operator's actual storage and monitoring setup. Local test storage does not
protect against losing the node.

Capacity under a production workload, node failure, other Kubernetes versions,
other Checkmk version transitions and commercial editions were not tested.
Kubernetes hosting remains outside Checkmk's officially supported installation
methods. See README.md for the operating requirements and recovery procedure.
