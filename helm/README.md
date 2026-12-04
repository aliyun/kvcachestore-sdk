# KVCacheStore Helm deployment

## Deploy the Repository Chart

The chart in `./helm` uses the public `0.8.0` GHCR images and an external Redis instance. It creates one Master Deployment, one DaemonSet containing EFC and Node-Manager, and an optional SDK Client Deployment with one replica. The Client is scheduled on a node running this release's EFC and shares its local socket and shared memory. Use Linux amd64 or arm64 nodes with IPv4 Pod networking and access to GHCR or a configured private mirror. Allow the Pods to reach Redis and each other on TCP port 22101.

From the repository root, save the following as `source-values.yaml`, replacing the Redis address and the cache-node selector with values for your cluster. The example selects nodes labeled `kvcs.io/cache=enabled`; use an existing label or label the intended nodes before installing. Add `node.tolerations` for the target nodes' taints if needed.

```yaml
image:
  repositoryPrefix: ghcr.io/aliyun/kvcs
redis:
  address: "<redis-host>:6379"
node:
  cluster: pool-a
  nodeSelector:
    kvcs.io/cache: enabled
client:
  enabled: true
```

For password-protected Redis, create a Secret in the release namespace and set `redis.existingSecret` to its name. The default key is `password`; use `redis.passwordKey` for a different key. Do not put the password in the values file or Redis address.

```bash
helm upgrade --install kvcs ./helm \
  --namespace kvcs --create-namespace \
  -f source-values.yaml --wait --timeout 5m
kubectl -n kvcs rollout status deployment/kvcs-master --timeout=5m
kubectl -n kvcs rollout status daemonset/kvcs-node --timeout=5m
kubectl -n kvcs rollout status deployment/kvcs-client --timeout=5m
kubectl -n kvcs exec deployment/kvcs-client -c client -- kvcs-client-smoke
```

The SDK client is enabled above for CLI and Python SDK validation; it is disabled by default. Set `client.enabled: false` when it is not needed.

The filesystem cache uses a disk-backed `emptyDir` at `/var/lib/kvcs-data`. Its data survives container restarts within the same Pod, but is lost when the Pod is deleted or replaced, including during upgrades or rescheduling. This chart does not provide persistent cache storage or mount raw devices. `efc.storage.sizeLimit` limits the `emptyDir`; it does not reserve disk space or impose an EFC quota. EFC may report the capacity of the underlying node filesystem rather than this limit.

When the Client is enabled, EFC and Client mount the same node-local `hostPath` directories: `/var/run/kvcs/<namespace>/<release>` for the socket and `/dev/shm/kvcs/<namespace>/<release>` for shared memory. Target nodes must have a tmpfs-backed `/dev/shm`, and cluster policy must permit these hostPath mounts. These directories are isolated by namespace and release, but are not automatically removed by Helm uninstall. Client and EFC must use the same UID. When the Client is disabled, both IPC volumes use `emptyDir`, and `efc.sharedMemorySize` limits the memory-backed shared-memory volume. With the Client enabled, that setting does not limit the hostPath; plan node shared-memory capacity and memory limits for peak concurrent transfers.

Master readiness requires a successful `/readyz` response. Its liveness check accepts HTTP 200 or 503 from that endpoint because Redis unavailability returns 503; an HTTP timeout, connection failure or unexpected status can trigger a restart after six consecutive failures. It checks the health handler's responsiveness, not every Master operation.

Use `source-values.yaml` for later upgrades of this chart. Its settings (`redis.address`, `image.repositoryPrefix`, `node.*`) differ from the published Chart's settings below. Do not install `./helm` with `my-values.yaml` from the next section or replace a published-package release with `./helm` in place.

## Deploy the Published Chart Package

The remaining sections apply only to the published `kvcs-helm-chart-0.8.0.tgz` package, using public GHCR images by default or a configured private mirror. Its disk backend, node groups and configuration schema are not features of the repository chart above.

### Helm Deployment Architecture

Helm creates DaemonSets by node group, with each target node running a data-plane Pod containing EFC and Node-Manager; Master uses a Deployment with 3 replicas by default. This document enables a Client Deployment with 1 replica, with the SDK and kvcs_cli built in for acceptance testing. The SDK connects to the local EFC through UDS and shared memory; cross-node data is transmitted over TCP or optional RDMA. Each component connects directly to the operator-provided Redis; Master does not forward read/write data.

## Prerequisite Resource Preparation

### Check the Deployment Environment

Deployment requirements: Linux x86_64/aarch64, runC, Kubernetes ≥ 1.20, and Helm version 3.8 or later.
1. Confirm the target cluster and verify that the current context points to the cluster for this deployment.
```bash
kubectl config current-context
```
2. View the nodes, record the target node names and node IPs, and confirm that the nodes are Ready.
```bash
kubectl get nodes -o wide
```
3. Check the Helm version; use Helm 3.8+ or Helm 4. Install the downloaded local Chart package directly; no OCI registry plugin is required.
```bash
helm version --short
```
4. Verify the data disk information.
```bash
lsblk -o NAME,PATH,SIZE,TYPE,FSTYPE,MOUNTPOINT
```

On each disk node, confirm that the data disk capacity meets the plan and that the device is an entire physical disk or an LVM logical volume dedicated to KVCS. Do not use the system disk or any device that contains other business data or is in use by another application. Grouping means placing nodes with the same deployment configuration in one group; nodes in the same group share one disk.devices configuration. For example, if /dev/nvme2n1 is specified, every node in that group must have an available data disk at that path. Nodes with different device paths must be placed in separate groups.
5. Check for occupied ports. The following are the default service ports of the 0.8.0 Helm Chart; for earlier versions, refer to the corresponding configuration. Check for host port conflicts before deployment and allow 9000/TCP between nodes. Allow access to management, probe, and metrics ports only from the corresponding management endpoints, kubelet, and collectors.

| Component | Default Port | Purpose | Scope of Port Usage |
|------|------------|------|------------|
| EFC | `9000/TCP` | Cross-node cache reads/writes | Host network of data-plane nodes |
| EFC | `22202/TCP` | gRPC interface; the Client in this document uses the local UDS | Host network of data-plane nodes |
| EFC | `10280/TCP` | Disk management | Host network of disk nodes |
| EFC | `9093/TCP` | Prometheus metrics; disabling collection does not stop the listener | Host network of data-plane nodes |
| Node-Manager | `9092/TCP` | Prometheus metrics | Host network of data-plane nodes |
| Node-Manager | `9192/TCP` | Readiness probe `/readyz` | Host network of data-plane nodes |
| Master | `9091/TCP` | Prometheus metrics | Master Pod network; does not occupy host ports |
| Master | `9192/TCP` | Readiness probe `/readyz` | Master Pod network; does not conflict with Node-Manager |

### Label the Target Nodes

Each group in dataPlane.groups is named by name, and nodeSelector selects nodes with the corresponding labels. Helm creates one DaemonSet for each group. This document uses kvcs.io/backend=disk and kvcs.io/backend=diskless to distinguish disk and diskless groups. The labels must match the nodeSelector in the YAML, and the node sets selected by the groups must not overlap.
1. Label the disk nodes. When disk device layouts are identical, run the following command for each node that provides cache capacity. When layouts differ, use the group labels in step 4 of this section instead, and do not run the command in this step.
```bash
kubectl label node "<disk-node-name>" kvcs.io/backend=disk
```
2. Label the diskless compute nodes. The diskless group also runs EFC and Node-Manager, but does not provide local storage capacity. Skip this step if there are no such nodes.
```bash
kubectl label node "<diskless-compute-node-name>" kvcs.io/backend=diskless
```
3. Verify the labels; each target node belongs to only one group. If existing labels conflict, check the previous deployment first rather than overwriting them directly.
```bash
kubectl get nodes -L kvcs.io/backend
```

4. Split disk groups when disk device layouts differ (as needed).
```bash
kubectl label node "<node-name-using-/dev/nvme2n1>" kvcs.io/backend=disk-a
kubectl label node "<node-name-using-/dev/nvme3n1>" kvcs.io/backend=disk-b
```

When splitting is needed, use these two labels instead of the disk label above, and run only the command for the group to which each node belongs. In the subsequent YAML, split the original disk group into disk-a and disk-b: set nodeSelector to \{kvcs.io/backend: disk-a\} and \{kvcs.io/backend: disk-b\}, respectively, and set efc.disk.devices to \[/dev/nvme2n1\] and \[/dev/nvme3n1\], respectively; set client.group to one of these group names.

### Prepare the Kubernetes Namespace

This document uses kvcs as an example Kubernetes namespace; users should determine the name according to their environment. Run the following command to create the target namespace if it does not exist; skip it if it already exists. If using a different name, replace the name in the creation command and all subsequent -n kvcs parameters.
```bash
kubectl create namespace kvcs
```

### GHCR Container Images

This example uses version 0.8.0; use matching Chart, component-image, and SDK versions.

By default, Kubernetes pulls the four public component images directly from GitHub Container Registry (GHCR). No OSS image archives, manual image loading, or uploads to another registry are required. The image tags support Linux amd64 and arm64; Kubernetes selects the image matching each node's architecture.

| Component | GHCR Image |
|---------|----------|
| EFC | `ghcr.io/aliyun/kvcs/kvcs-efc:0.8.0` |
| Node-Manager | `ghcr.io/aliyun/kvcs/kvcs-node-manager:0.8.0` |
| Master | `ghcr.io/aliyun/kvcs/kvcs-master:0.8.0` |
| Client | `ghcr.io/aliyun/kvcs/kvcs-sdk-client:0.8.0` |

The Client image includes the SDK and `kvcs_cli`; no separate SDK download is needed for the validation steps below.

### Optional: Use a Private Registry

If nodes cannot reach GHCR, copy the images from a machine with access to both registries. Skopeo's `--all` preserves amd64 and arm64 images.

```bash
set -euo pipefail
REGISTRY="<private-registry-host>"
skopeo login "$REGISTRY"

for component in efc node-manager master sdk-client; do
  skopeo copy --all \
    "docker://ghcr.io/aliyun/kvcs/kvcs-${component}:0.8.0" \
    "docker://${REGISTRY}/kvcs/kvcs-${component}:0.8.0"
done
```

Set the mirror prefix in your values:
- Repository chart: `image.repositoryPrefix: "<private-registry-host>/kvcs"`
- Published Chart package: `image.registry: "<private-registry-host>/kvcs"`

For authenticated pulls, create an image-pull Secret in the release namespace and reference it:

```yaml
image:
  pullSecrets:
    - name: kvcs-registry
```

For fully air-gapped clusters, transfer the images using the private registry's offline export/import procedure, preserving both architectures.

## Helm Chart Deployment

Version 0.8.0 is recommended for deployment.

### Prepare the Helm Chart and Registry Access

1. Download the Helm Chart. This download is only the Chart archive, not a container image.
```bash
curl -fL "https://kvcachestore.oss-cn-hangzhou.aliyuncs.com/helm/kvcs-helm-chart-0.8.0.tgz" -o "kvcs-helm-chart-0.8.0.tgz"
```

The Chart is architecture-independent; keep it in the current directory for the subsequent Helm commands.

2. Ensure that every target node can pull images from the configured registry. By default, set `image.registry: ghcr.io/aliyun/kvcs` in `my-values.yaml`; these public images do not require image pull secrets. For a private mirror, follow [Optional: Use a Private Registry](#optional-use-a-private-registry) and configure its prefix and pull secrets as needed.

### Write the Deployment Configuration

1. Save my-values.yaml.

Save the following minimal configuration as my-values.yaml, replacing the Redis information and disk device paths. Use `image.registry: ghcr.io/aliyun/kvcs` for the default public GHCR images, or replace it with your private mirror prefix. Settings not listed use the Chart defaults; see the appendix for the complete set of adjustable settings.
```yaml
cluster: pool-a
redis:
  addr: "<redis-host>:6379"
  password: "<redis-password>"  # Use an empty string if there is no password.
  db: 0

image:
  registry: ghcr.io/aliyun/kvcs
  pullPolicy: IfNotPresent
  efc: {repository: kvcs-efc, tag: "0.8.0"}
  nodeManager: {repository: kvcs-node-manager, tag: "0.8.0"}
  master: {repository: kvcs-master, tag: "0.8.0"}
  sdkClient: {repository: kvcs-sdk-client, tag: "0.8.0"}

logOutput: stdout
monitoring: {enabled: false}

client:
  enabled: true
  kind: Deployment
  replicas: 1
  group: disk
  tolerateControlPlane: false

dataPlane:
  tolerateControlPlane: false
  groups:
    - name: disk
      nodeSelector: {kvcs.io/backend: disk}
      efc:
        backend: disk
        disk:
          devices: [/dev/nvme2n1] # Replace with the actual data disk for this group.
          init:
            mode: apply
            devices: []          # Writes to disk occur only when disk paths authorized for initialization are specified; existing USSFS is skipped.
    - name: diskless              # Remove this group if there are no diskless nodes.
      nodeSelector: {kvcs.io/backend: diskless}
      efc: {backend: diskless}
```

The `client` configuration starts a Client Pod with the SDK and `kvcs_cli` built in as part of the Helm deployment, for subsequent acceptance testing. When integrating application Pods with KVCS, refer to this Client Pod's node selection, hostPath mounts, and environment variable configuration, share the Socket and shared-memory directories with the EFC on the same node, and use the same UID.

2. Adjust according to the node configuration.
1. Disk nodes only: remove the `diskless` group and leave the remaining configuration unchanged.
2. Different disk device layouts: split nodes into independent groups such as disk-a and disk-b according to the label examples above, and configure name, nodeSelector, and efc.disk.devices separately for each group. Group names and label values can be customized; the node sets selected by the groups must not overlap.
3. The default EFC memory limit is 8 GiB: adjust `dataPlane.efc.resources` according to object size and concurrency, and include shared memory in memory planning as well.
4. `cluster`: set the identifier for this cache pool; do not reuse it for different pools in the same Redis DB. `cluster` is not a security isolation boundary.

Merge the following configuration into `my-values.yaml` as needed, retaining only one instance of each top-level field with the same name, and deploy it together with the base configuration.

3. Enable RDMA.

If RDMA is needed, first confirm the device and network prerequisites, then add the following configuration.
```bash
ibv_devices
```

Confirm the available RDMA devices and a supported RDMA driver, and verify that the devices are visible in the EFC container and that the network and memory registration permissions meet the requirements.
```bash
ip link show
```

Verify the network interface name corresponding to RDMA and configure the actual devices; do not copy someone else's network interface name.
```yaml
dataPlane:
  efc:
    remote:
      rdma:
        enabled: true
        netDev: "<actual-network-interface-name>"
        ibDev: "<actual-RDMA-device-name>"
```

Recreate EFC after enabling RDMA for it to take effect. Initialization failure may cause startup failure; automatic fallback to TCP is not guaranteed.

4. Enable Prometheus Collection.

If Prometheus metrics collection is needed, first confirm the collector prerequisites, then add the following configuration.
```bash
kubectl get crd podmonitors.monitoring.coreos.com
```

Confirm that the cluster already has the PodMonitor CRD and a collector that supports it.
```yaml
monitoring:
  enabled: true
  clusterid: pool-a
  interval: 30s

dataPlane:
  efc:
    metrics:
      addr: ":9093"
```

After upgrading, check whether the collector discovers this release. Disabling `monitoring.enabled` only prevents PodMonitor creation; it does not disable the metrics endpoints.

### [Optional] Precheck Disks

init.mode defaults to apply in the YAML in this document. This section is optional and only serves to double-check the device paths of disks that KVCS will format and manage; temporarily change it to plan when a recheck is needed, without performing formatting. If no recheck is needed, proceed directly to “Initialize Disks”.

On subsequent starts, the same disk already formatted with USSFS skips repeated formatting (`SKIPPED`) and is still mounted and managed normally by KVCS; if no initialization is needed, keep `init.devices: []` and proceed directly to “Start Components”.

1、Configure a read-only check

In the `disk` group of `my-values.yaml`, replace `efc.disk.init` with the following.
```yaml
init:
  mode: plan
  force: false
  devices:
    - /dev/nvme2n1
```

`disk.devices` lists the disks used at runtime, and `disk.init.devices` lists the targets for this initialization; if the runtime disks also need initialization, fill in both lists. Only physical whole disks or LVM LVs are allowed as targets.

2、Start the precheck
```bash
helm upgrade --install kvcs "./kvcs-helm-chart-0.8.0.tgz" -n kvcs -f my-values.yaml
```

Run the read-only `plan`; do not add `--wait` or `--atomic` at this stage.

3、Find the Pod on each node
```bash
kubectl -n kvcs get pods -l 'app.kubernetes.io/instance=kvcs,app.kubernetes.io/component=data-plane' -o wide
```

Record the Pod name corresponding to each node with disks.

4、View the check report
```bash
kubectl -n kvcs logs "<data-plane Pod name on a node with disks>" -c disk-init
```

Check the device identity, capacity, and serial/wwid on each node; proceed only when the targets are authorized and are `UNFORMATTED` or `SKIPPED`. Stop if a target is `REJECTED/BLOCKED` or the report is incomplete.

`UNFORMATTED` means initialization is pending, and it is expected that the Pod has not started in plan mode; `SKIPPED` means USSFS already exists and formatting will not be repeated.

### Initialize Disks

**Warning: apply writes to the target disks. The absence of a filesystem signature does not mean there is no business data; you must confirm that the device paths and device identities are correct, that the original data may be discarded, and that no other EFC is using the target disks.**

1、Configure initialization targets

Configure efc.disk.init in the disk group of my-values.yaml, and set devices to the confirmed device paths of disks to be formatted by KVCS; if you performed the precheck, change only mode to apply, leave the device list unchanged, and keep force: false.
```yaml
init:
  mode: apply
  force: false
  devices:
    - /dev/nvme2n1
```

2、Run initialization
```bash
helm upgrade --install kvcs "./kvcs-helm-chart-0.8.0.tgz" -n kvcs -f my-values.yaml
```

Create or update Pods and perform initialization; the same disk on the same node must not be initialized concurrently.

3、Query the new Pods
```bash
kubectl -n kvcs get pods -l 'app.kubernetes.io/instance=kvcs,app.kubernetes.io/component=data-plane' -o wide
```

Retrieve the new Pod name on each node again; do not reuse the names of old Pods that have been replaced.

4、Check initialization results
```bash
kubectl -n kvcs logs "<new data-plane Pod name on a node with disks>" -c disk-init
```

Each node must report `overall_success=true`, and each disk must report `FORMATTED` or `SKIPPED`; investigate failures first, as completed disk writes will not be rolled back.

### Start Components

1、Install or update the release
```bash
helm upgrade --install kvcs "./kvcs-helm-chart-0.8.0.tgz" -n kvcs -f my-values.yaml --wait --timeout 15m
```

Start the components with the complete configuration; use mode: apply when init.devices is nonempty. Already formatted disks will not be formatted again.

2、Check readiness
```bash
kubectl -n kvcs get pods -l app.kubernetes.io/instance=kvcs -o wide
```

Confirm that the Master, EFC/Node-Manager on each target node, and clients are all Ready; if Node-Manager keeps waiting for node\_id, check the EFC logs first.

## Validation and Upgrades

### Verify the Deployment
```bash
# Run with Bash; stop if a command fails.
set -euo pipefail
# Get the Client Pod for this deployment.
CLIENT_POD=$(kubectl -n kvcs get pods -l 'app.kubernetes.io/instance=kvcs,app.kubernetes.io/component=client' -o jsonpath='{.items[0].metadata.name}')
# List online nodes; nodes with disks should report nonzero capacity.
kubectl -n kvcs exec "$CLIENT_POD" -c client -- kvcs_cli node-list --cluster pool-a --status online
# Fill in the NODE_ID of a node with disks from the previous step; for cross-node verification, select a node on a different host; for a single-node deployment, select the local node.
TARGET_NODE_ID="<IP of a node with disks>:9000"
# Generate a distinct SDK namespace name for this test run.
TEST_NS="kvcs-check-$(date +%s)-$$"
# Create a test namespace.
kubectl -n kvcs exec "$CLIENT_POD" -c client -- kvcs_cli ns-create --name "$TEST_NS" --space-limit 1048576
# Write a small object to the specified node with disks.
kubectl -n kvcs exec "$CLIENT_POD" -c client -- kvcs_cli put --ns "$TEST_NS" --key probe --value hello-kvcs --location "$TARGET_NODE_ID"
# Read without specifying a location; hello-kvcs must be returned. A successful exit alone does not count as a pass.
kubectl -n kvcs exec "$CLIENT_POD" -c client -- kvcs_cli get --ns "$TEST_NS" --key probe
# Delete the test object.
kubectl -n kvcs exec "$CLIENT_POD" -c client -- kvcs_cli delete --ns "$TEST_NS" --key probe
# Delete the test namespace; cleanup is asynchronous in the background.
kubectl -n kvcs exec "$CLIENT_POD" -c client -- kvcs_cli ns-delete --name "$TEST_NS"
# View the last 20 log lines from each EFC to check for abnormalities.
kubectl -n kvcs logs -l 'app.kubernetes.io/instance=kvcs,app.kubernetes.io/component=data-plane' -c efc --tail=20 --prefix
```

### Upgrade and Uninstall

1、View the release history
```bash
helm history kvcs -n kvcs
```

Record the current revision, and back up the configuration and Redis before upgrading.

2、Upgrade to a specified version
```bash
helm upgrade kvcs "./kvcs-helm-chart-0.8.0.tgz" -n kvcs -f my-values.yaml --wait --timeout 15m
```

Before upgrading, follow “Prepare the Helm Chart and GHCR Access” to download the target-version Chart and confirm that the four matching component image tags are available on GHCR. Change the example version 0.8.0 in the upgrade command and the four image tags in the configuration to the same target version; keep `image.registry: ghcr.io/aliyun/kvcs`. If retaining the initialization configuration, keep mode: apply; disks with existing USSFS skip formatting. Access will be interrupted while the data plane is recreated; rerun “Verify the Deployment” after upgrading.

3、Roll back as needed
```bash
helm rollback kvcs "<target revision>" -n kvcs --wait --timeout 15m
```

First confirm that GHCR still serves the images corresponding to the target revision and that the old version is compatible with the SDK, disks, and metadata; Helm rollback does not restore Redis data or disk formats.

4、Uninstall
```bash
helm uninstall kvcs -n kvcs
```

First stop business access and back up the configuration and Redis; uninstallation does not actively erase disks and does not guarantee that redeployment will hit the old cache. Do not forcibly delete data-plane Pods with a zero grace period.

## Appendix

### Full Configurable Settings

The following lists the configurable settings for KVCacheStore deployment with the 0.8.0 Chart, for adjustment as needed; the minimal example in the main text is sufficient for deployment. Standard parameters use the Chart defaults, and advanced parameters use the actual defaults of the accompanying EFC; the GHCR registry, client, logging, and other settings follow the deployment choices in the main text, with differences noted in comments. Empty dictionaries and lists mean no additional rules; network interfaces, regions, and similar settings have no universal defaults and are not filled in on your behalf.
```yaml
# This full reference applies to 0.8.0; keep the Chart, all four component images, and SDK versions consistent.
# The configuration contains a Redis password; do not commit it to a public repository. Replace device paths and service addresses with actual values.
# Example cache-pool identifier; overrides the published Chart default.
cluster: pool-a
logLevel: info                  # debug / info / warn / error; temporarily set to debug for troubleshooting.
logOutput: stdout               # Selected in this document; the Chart defaults to file. Only the main EFC log is redirected to stderr; underlying libraries and NM/Master still write to files.

redis:
  addr: "<redis-host>:6379"      # Required: external Redis, with no universal default address.
  password: "<redis-password>"  # Set to "" when there is no password; the Chart defaults to an empty password.
  db: 0                         # Redis DB number used by Master / Node-Manager.

image:
  registry: ghcr.io/aliyun/kvcs # Public GHCR images; the Chart defaults to empty, meaning no registry prefix.
  pullPolicy: IfNotPresent      # Existing images are reused; set to Always to check GHCR on each start.
  pullSecrets: []               # Public GHCR images do not require pull secrets.
  efc:
    repository: kvcs-efc
    tag: "0.8.0"                # Explicit version; when the Chart default is empty, appVersion is used.
  nodeManager:
    repository: kvcs-node-manager
    tag: "0.8.0"
  master:
    repository: kvcs-master
    tag: "0.8.0"
  sdkClient:
    repository: kvcs-sdk-client
    tag: "0.8.0"

location:
  region: ""                    # Node region; no universal default. Enter the actual value when known.
  az: ""                        # Node availability zone; no universal default.
  hpnZone: ""                   # HPN network zone; no universal default. Do not substitute an AZ name.

# PodMonitor scraping; disabling scraping resources does not disable the service's own metrics listener.
monitoring:
  enabled: false                # Disabled in this document; the Chart defaults to true. Enabling requires an existing PodMonitor CRD and collector in the cluster.
  path: /metrics
  interval: 30s                 # Prometheus scrape interval.
  clusterid: pool-a             # Cluster label specified in this document; the Chart defaults to empty. Required when scraping is enabled.

# Master uses the ordinary Pod network and does not occupy host ports.
# In all probes, periodSeconds/timeoutSeconds are in seconds; failureThreshold is the number of consecutive failures.
master:
  enabled: true
  replicas: 3                   # A soft constraint spreads replicas across different nodes where possible; it does not guarantee one replica per node.
  metricsPort: 9091
  healthPort: 9192               # /readyz readiness check.
  nodeSelector: {}              # No node restriction by default; example: {"kvcs.io/control": "true"}.
  tolerations: []               # No additional taint tolerations by default; specify exact rules for the target nodes' actual taints.
  resources:
    requests: {cpu: 200m, memory: 256Mi} # 1000m = 1 core; requests are used for scheduling.
    limits: {memory: 1Gi}        # Hard memory limit; no CPU limit by default.
  probes:
    enabled: true
    startup: {periodSeconds: 5, timeoutSeconds: 3, failureThreshold: 6}
    readiness: {periodSeconds: 10, timeoutSeconds: 3, failureThreshold: 3}

# Built-in SDK/kvcs_cli client; application Pods should refer to its node selection, shared mounts, and environment variables.
client:
  enabled: true                 # Enabled in this document for acceptance testing; the Chart defaults to false.
  kind: Deployment              # Selected in this document; the Chart defaults to DaemonSet (one per matching node).
  replicas: 1                   # Applies only to Deployment.
  group: disk                   # Select the data-plane group when there are multiple groups; the Chart defaults to empty and can follow automatically with a single group.
  nodeSelector: {}              # When empty, inherits the selected group's labels; nonempty values replace the inherited values.
  affinity: {}                  # The client's own affinity; not automatically inherited from the data-plane group.
  tolerateControlPlane: false   # Disabled in this document; the Chart defaults to true, automatically tolerating only control-plane/NoSchedule.
  tolerations: []               # Not automatically inherited from the data-plane group; specify GPU and other taints separately.
  priorityClassName: ""         # Unspecified by default; a nonempty value must name an existing PriorityClass in the cluster.
  injectRedis: true             # Inject Redis address/password; false only stops automatic injection and does not prohibit manual configuration.
  extraEnv: []                  # Additional Kubernetes env entries; example: [{name: "VARIABLE_NAME", value: "value"}].
  socketMountPath: /var/run/kvcs # Explicit default mount path; an empty Chart value follows the selected group's path.
  shmMountPath: /dev/shm         # Same as above; both sides mount the same host directory, and the application SDK path must match.
  resources:
    requests: {cpu: 100m, memory: 256Mi}
    limits: {memory: 1Gi}        # Adjust for object size/batch size/concurrency; this does not represent available shared-memory capacity.

# The data plane uses host networking; each group uses this section as a shared baseline, with group fields overriding shared values.
# Dictionaries are deep-merged; lists such as devices/tolerations are replaced as a whole. The node scopes of groups must not overlap.
dataPlane:
  enabled: true
  nodeSelector: {}              # With groups, filtered by labels within each group; without groups, an empty value matches all schedulable nodes.
  affinity: {}                  # Kubernetes affinity rules are passed through unchanged and can be overridden within a group.
  priorityClassName: ""         # Unspecified by default; do not invent a priority class name that does not exist in the cluster.
  podLabels: {}                 # No extra Pod labels by default.
  podAnnotations: {}            # No extra Pod annotations by default.
  tolerateControlPlane: false   # Disabled in this document; the Chart defaults to true.
  tolerations: []               # Example: [{key: "dedicated-taint-name", operator: "Exists", effect: "NoSchedule"}].
  terminationGracePeriodSeconds: 60 # Termination grace period; do not forcibly delete data-plane Pods with zero grace period.

  ipc:
    hostPath: true              # Share host directories with application/Client Pods on the same node; false prevents sharing across Pods.
    socketDir: /var/run/kvcs    # Host Socket directory.
    socketName: efc-grpc.sock   # If changed, update the client Socket path to match.
    socketMountPath: /var/run/kvcs # Explicit default path; the Chart's original empty value follows socketDir.
    shmDir: /dev/shm            # Host shared-memory directory; a changed path must already exist and be tmpfs.
    shmMountPath: /dev/shm      # Shared-memory path inside the EFC container.

  efc:
    backend: disk              # disk / diskless / fs / tmpfs; mem/lmdb are for functional verification only.
    port: 9000                 # Cross-node service port, node_id = host IP:port; allow access between nodes.
    workerThreads: 8           # Number of worker threads, not a hard limit on concurrent requests.
    remoteIoThreads: 4         # Number of cross-node I/O threads.
    shmSize: 2Gi               # emptyDir capacity only when ipc.hostPath=false; has no effect in this example.
    dataDir: ""                # Default selected by backend: /apsarapangu/ for disk and others, /dev/shm/kvcs-data for tmpfs.
    staleCleanupIntervalSeconds: 60 # Cleanup interval for stale client SHM registrations; <=0 disables it. Unit: seconds.
    extraPanguFlags: {}         # Extra flags for the underlying local-disk library; values must be strings, e.g. {pangu_cslib_port: "10280"}.

    # The following explicitly specify the built-in defaults of EFC 0.8.0; most of these advanced options are null (no override) in the original Chart.
    grpcPort: 22202            # TCP gRPC port; 0 disables TCP while retaining the local UDS.
    grpcAddr: "0.0.0.0"        # TCP gRPC listen address.
    logDir: /var/log/kvcs/server # EFC file-log directory.
    pollMs: 10                 # Main-loop idle polling interval, in milliseconds.
    mapSize: 1073741824         # LMDB key/value map capacity, 1GiB; not used by disk/diskless.
    keyFormat: 0               # 0=KeyV1, 99=Raw; must match the SDK.
    metrics:
      addr: ":9093"            # Occupies the host metrics port; setting it to empty does not guarantee disabling the listener, as the program may fall back to the local default address.
      logEnabled: true         # Periodically output metrics logs.
      logIntervalSec: 10       # Metrics log interval, in seconds.
    remote:
      tcpNotsentLowatBytes: 0   # 0 leaves TCP_NOTSENT_LOWAT unset; nonzero values are in bytes.
      sessionMemBudget: 4294967296 # Per-I/O-thread stream staging budget, 4GiB; neither preallocated nor total-memory protection.
      streamThreshold: 1048576 # Stream threshold, 1MiB by default; nonzero values are limited to 64KiB–2MiB. Values above the threshold use stream.
      streamWindow: 8          # Number of stream chunks in flight; increasing this may increase memory usage.
      rdma:
        enabled: false         # TCP by default; before enabling, verify the network interface, driver, verbs, and container access permissions.
        netDev: ""             # No network interface specified by default; when enabling, enter an actual network interface, e.g. eth0.
        ibDev: ""              # No RDMA device specified by default; enter an actual device, e.g. mlx5_0.
        preferIpv6: true       # Prefer IPv6 for RDMA addresses.

    # Applies only when tmpfs local-LRU is already enabled; specifying these parameters does not automatically enable local-LRU.
    localLru:
      highWatermark: 0.80      # Usage ratio at which eviction starts.
      lowWatermark: 0.70       # Usage ratio at which eviction stops; requires low < high < emergency.
      emergencyWatermark: 0.92 # Emergency eviction watermark; once reached, skip rate-limit waits.
      checkIntervalMs: 500     # Watermark check interval, in milliseconds.
      batchSize: 128          # Eviction batch size per round.
      keyRateLimit: 5000       # Keys/second; 0 removes the corresponding rate limit.
      byteRateLimit: 268435456 # 256MiB/second; 0 removes the corresponding rate limit.

    disk:
      devices: []              # No universal default device names; specify actual disks in use in the disk group below.
      init:
        mode: apply            # Selected in this document; the Chart defaults to empty. plan is read-only; apply initializes authorized targets.
        force: false           # true allows clearing other filesystems/partition tables; it does not bypass in-use checks.
        devices: []            # No initialization by default; nonempty values write to disks. Existing USSFS skips repeat formatting.

    # Used only when backend=fs; directories must be nonempty. Configure extraVolumes/extraVolumeMounts if persistence is needed.
    fs:
      dirs: []                 # No universal default directory; example: [/mnt/kvcs-fs]. Without a volume mount, data goes into the container's writable layer.
      readChunkSize: 1048576   # Maximum chunk size per read, 1MiB; valid range: 1–4194304 bytes.
      writeChunkSize: 1048576  # Maximum chunk size per write, 1MiB; same valid range.
    tmpfs:
      capacityBytes: 0         # Unconfigured by default; must be >0 when switching to tmpfs, e.g. 2147483648 (2GiB).

    securityContext:
      privileged: true         # EFC container privileges; adding capabilities does not automatically disable privileged inherited through merging.
    extraEnv: []               # Variables not modeled by the Chart can be added; do not duplicate names of Chart-managed variables.
    extraVolumeMounts: []       # Kubernetes volumeMount entries, used with extraVolumes below.
    resources:
      requests: {cpu: "2", memory: 4Gi}
      limits: {memory: 8Gi}     # Adjust for object size/batch size/concurrency and account for SHM; no CPU limit by default.
    probes:
      enabled: true
      startup: {periodSeconds: 5, timeoutSeconds: 3, failureThreshold: 120}
      readiness: {periodSeconds: 10, timeoutSeconds: 3, failureThreshold: 3}
      liveness: {periodSeconds: 10, timeoutSeconds: 2, failureThreshold: 3} # Process check; detection of hangs is not guaranteed.

  extraVolumes: []              # No additional volumes by default; example: [{name: fs0, hostPath: {path: /data/kvcs/fs0, type: DirectoryOrCreate}}].
  nodeManager:
    metricsPort: 9092          # Occupies the host Prometheus metrics port.
    healthPort: 9192           # Occupies the host /readyz port.
    heartbeatIntervalSeconds: 5 # Node heartbeat interval, in seconds.
    gracePeriodSeconds: 30     # Seconds to wait for in-flight operations when a node voluntarily goes offline; does not control heartbeat timeout.
    gc:
      highWatermark: 0.85      # Start garbage collection when local usage reaches 85%.
      lowWatermark: 0.70       # Stop after garbage collection brings usage to 70%; must be below the high watermark.
      batchSize: 100          # Number of keys collected per batch.
      keyRateLimit: 5000       # Target rate limit in keys/second.
      byteRateLimit: 104857600 # Target rate limit in logical bytes, 100MiB/second; bursts allowed, not a hard limit on disk throughput.
      checkIntervalSeconds: 10 # Watermark check interval, in seconds.
    tasks:
      pollIntervalSeconds: 1  # Control-plane task polling interval, in seconds.
    resources:
      requests: {cpu: 100m, memory: 128Mi}
      limits: {memory: 512Mi}
    probes:
      enabled: true
      startup: {periodSeconds: 5, timeoutSeconds: 3, failureThreshold: 6}
      readiness: {periodSeconds: 10, timeoutSeconds: 3, failureThreshold: 3}

  # Grouping example in this document; the Chart defaults to [], meaning a single group. Each group can override the shared dataPlane fields above.
  groups:
    - name: disk
      nodeSelector: {kvcs.io/backend: disk}
      efc:
        backend: disk
        disk:
          devices: [/dev/nvme2n1] # Replace with actual device names; use separate groups for different device layouts.
    - name: diskless            # Delete this group if there are no diskless nodes.
      nodeSelector: {kvcs.io/backend: diskless}
      efc: {backend: diskless}
```
