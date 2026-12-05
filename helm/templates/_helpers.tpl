{{- define "kvcs.labels" -}}
app.kubernetes.io/name: kvcs
app.kubernetes.io/instance: {{ .Release.Name }}
app.kubernetes.io/version: {{ .Chart.AppVersion | quote }}
app.kubernetes.io/managed-by: {{ .Release.Service }}
{{- end -}}

{{- define "kvcs.image" -}}
{{- $tag := .img.tag | default .root.Chart.AppVersion -}}
{{- if hasPrefix "REPLACE_" $tag -}}
{{- fail (printf "%s image tag is not set: the repository chart has a placeholder version. Use kvcs-helm-chart-<VERSION>.tgz (appVersion is set during packaging), or explicitly set --set image.<component>.tag=<version>" .img.repository) -}}
{{- end -}}
{{- if .root.Values.image.registry -}}
{{ .root.Values.image.registry }}/{{ .img.repository }}:{{ $tag }}
{{- else -}}
{{ .img.repository }}:{{ $tag }}
{{- end -}}
{{- end -}}

{{- define "kvcs.validateRedis" -}}
{{- if not .Values.redis.addr -}}
{{ fail "redis.addr is required: --set redis.addr=<host:port>" }}
{{- end -}}
{{- end -}}

{{- define "kvcs.usesKvcachestore" -}}
{{- if or (eq .backend "kvcachestore") (has "kvcachestore" (.extraBackends | default list)) -}}true{{- end -}}
{{- end -}}

{{- define "kvcs.validateBackend" -}}
{{- $efc := .efc -}}
{{- $where := ternary (printf "dataPlane.groups[%s]" .group) "dataPlane" (ne .group "") -}}
{{- if $efc.disk.mode -}}
{{ fail (printf "%s.efc.disk.mode is deprecated: use dataPlane.efc.backend (nvme -> disk, diskless -> diskless)" $where) }}
{{- end -}}
{{- $known := list "disk" "diskless" "kvcachestore" "fs" "tmpfs" "mem" "lmdb" -}}
{{- if not (has $efc.backend $known) -}}
{{ fail (printf "%s.efc.backend=%s is unsupported (supported: %s)" $where $efc.backend (join " / " $known)) }}
{{- end -}}
{{- $init := $efc.disk.init | default dict -}}
{{- $declaredInit := dig "efc" "disk" "init" (dict) .overrides -}}
{{- if and $init.devices (or (eq $efc.backend "disk") (eq .group "") $declaredInit.devices) -}}
{{- if ne $efc.backend "disk" -}}
{{ fail (printf "%s.efc.disk.init.devices requires backend=disk; current backend=%s" $where $efc.backend) }}
{{- end -}}
{{- $initMode := toString ($init.mode | default "") -}}
{{- if not (has $initMode (list "plan" "apply")) -}}
{{ fail (printf "%s.efc.disk.init.mode=%s is unsupported: use plan or apply when init.devices is nonempty" $where $initMode) }}
{{- end -}}
{{- if and (hasKey $init "force") (not (kindIs "bool" $init.force)) -}}
{{ fail (printf "%s.efc.disk.init.force must be a boolean (true or false), not a string or number" $where) }}
{{- end -}}
{{- end -}}
{{- if eq $efc.backend "disk" -}}
{{- if not $efc.disk.devices -}}
{{ fail (printf "%s: backend=disk requires an efc.disk.devices list" $where) }}
{{- end -}}
{{- end -}}
{{- if eq $efc.backend "tmpfs" -}}
{{- if not (gt (int64 $efc.tmpfs.capacityBytes) (int64 0)) -}}
{{ fail (printf "%s: backend=tmpfs requires efc.tmpfs.capacityBytes > 0" $where) }}
{{- end -}}
{{- end -}}
{{- if eq $efc.backend "fs" -}}
{{- if not $efc.fs.dirs -}}
{{ fail (printf "%s: backend=fs requires an efc.fs.dirs list" $where) }}
{{- end -}}
{{- end -}}
{{- $extra := $efc.extraBackends | default list -}}
{{- range $b := $extra -}}
{{- if ne $b "kvcachestore" -}}
{{ fail (printf "%s: efc.extraBackends contains unsupported backend %s (EFC currently accepts only kvcachestore)" $where $b) }}
{{- end -}}
{{- end -}}
{{- if and (has "kvcachestore" $extra) (eq $efc.backend "kvcachestore") -}}
{{ fail (printf "%s: efc.extraBackends cannot contain kvcachestore with backend=kvcachestore (already a pure KVCacheStore backend)" $where) }}
{{- end -}}
{{- if include "kvcs.usesKvcachestore" $efc -}}
{{- if not $efc.kvcachestore.mountpoints -}}
{{ fail (printf "%s: %s requires an efc.kvcachestore.mountpoints list" $where (ternary "backend=kvcachestore" "efc.extraBackends containing kvcachestore" (eq $efc.backend "kvcachestore"))) }}
{{- end -}}
{{- range $i, $mp := $efc.kvcachestore.mountpoints -}}
{{- if ne (int64 ($mp.index | default 0)) (int64 (add1 $i)) -}}
{{ fail (printf "%s: efc.kvcachestore.mountpoints[%d].index must be %d (sequential from 1, matching list order)" $where $i (add1 $i)) }}
{{- end -}}
{{- if not $mp.mountpoint -}}
{{ fail (printf "%s: efc.kvcachestore.mountpoints[%d].mountpoint must not be empty" $where $i) }}
{{- end -}}
{{- end -}}
{{- end -}}
{{- end -}}

{{- define "kvcs.validateGroups" -}}
{{- $groups := .Values.dataPlane.groups | default list -}}
{{- $names := list -}}
{{- $sels := list -}}
{{- range $i, $g := $groups -}}
{{- $n := $g.name | default "" -}}
{{- if not $n -}}
{{ fail (printf "dataPlane.groups[%d] requires a name (used in resource names and labels)" $i) }}
{{- end -}}
{{- if not (regexMatch "^[a-z0-9]([-a-z0-9]*[a-z0-9])?$" $n) -}}
{{ fail (printf "dataPlane.groups[%d].name=%s is invalid: use a DNS label (lowercase letters, digits, and hyphens)" $i $n) }}
{{- end -}}
{{- if has $n $names -}}
{{ fail (printf "dataPlane.groups has duplicate group name: %s" $n) }}
{{- end -}}
{{- $names = append $names $n -}}
{{- if gt (len $groups) 1 -}}
{{- if and (not $g.nodeSelector) (not $g.affinity) -}}
{{ fail (printf "dataPlane.groups[%s]: each group requires nodeSelector or affinity in multi-group deployments to avoid sharing nodes and conflicting socket / node_id / mount_uuid" $n) }}
{{- end -}}
{{- if and $g.nodeSelector (not $g.affinity) -}}
{{- $key := toJson $g.nodeSelector -}}
{{- if has $key $sels -}}
{{ fail (printf "dataPlane.groups[%s]: nodeSelector matches another group; group placement must not overlap" $n) }}
{{- end -}}
{{- $sels = append $sels $key -}}
{{- end -}}
{{- end -}}
{{- end -}}
{{- end -}}

{{- define "kvcs.validateIpc" -}}
{{- $root := .root -}}
{{- $ctx := .ctx -}}
{{- $ipc := $ctx.ipc -}}
{{- $efc := $ctx.efc -}}
{{- $where := ternary (printf "dataPlane.groups[%s]" .group) "dataPlane" (ne .group "") -}}
{{- range $f := list "socketMountPath" "shmMountPath" -}}
{{- $v := get $ipc $f -}}
{{- if and $v (not (hasPrefix "/" $v)) -}}
{{ fail (printf "%s.ipc.%s=%s must be an absolute path" $where $f $v) }}
{{- end -}}
{{- end -}}
{{- $shmMount := $ipc.shmMountPath | default $ipc.shmDir -}}
{{- if $efc.dataDir -}}
{{- if or (eq $shmMount $efc.dataDir) (hasPrefix (printf "%s/" $efc.dataDir) $shmMount) -}}
{{ fail (printf "%s: shared memory mountpoint (%s) must not equal or be inside efc.dataDir (%s); EFC rejects this at startup" $where $shmMount $efc.dataDir) }}
{{- end -}}
{{- end -}}
{{- range $k, $v := $efc.extraPanguFlags -}}
{{- if ne (kindOf $v) "string" -}}
{{ fail (printf "%s: efc.extraPanguFlags.%s must be a string (e.g. \"10280\"); Helm parses unquoted numbers as float64 and renders large integers in scientific notation" $where $k) }}
{{- end -}}
{{- end -}}
{{- range $k, $v := $efc.extraCpfsFlags -}}
{{- if ne (kindOf $v) "string" -}}
{{ fail (printf "%s: efc.extraCpfsFlags.%s must be a string (e.g. \"0\"); Helm parses unquoted numbers as float64 and renders large integers in scientific notation" $where $k) }}
{{- end -}}
{{- end -}}
{{- if $root.Values.monitoring.enabled -}}
{{- range $e := $efc.extraEnv -}}
{{- if eq $e.name "KVCS_METRICS_ADDR" -}}
{{ fail (printf "%s: with monitoring.enabled=true, set the EFC metrics address via dataPlane.efc.metrics.addr, not KVCS_METRICS_ADDR in efc.extraEnv; overriding the injected value leaves efc-metrics and PodMonitor using addr, silently breaking scraping" $where) }}
{{- end -}}
{{- end -}}
{{- end -}}
{{- end -}}

{{- define "kvcs.nodemanagerEnv" -}}
{{- $root := .root -}}
{{- $ctx := .ctx -}}
{{- $nm := $ctx.nodeManager -}}
{{- $socketMount := $ctx.ipc.socketMountPath | default $ctx.ipc.socketDir -}}
- name: KVCS_CLUSTER
  value: {{ $root.Values.cluster | quote }}
- name: KVCS_EFC_SOCKET
  value: {{ printf "%s/%s" $socketMount $ctx.ipc.socketName | quote }}
- name: KVCS_NODE_CLASS
  value: "1"
{{- with $root.Values.location }}
- name: KVCS_REGION
  value: {{ .region | quote }}
- name: KVCS_AZ
  value: {{ .az | quote }}
- name: KVCS_HPN_ZONE
  value: {{ .hpnZone | quote }}
{{- end }}
- name: KVCS_REDIS_ADDR
  value: {{ $root.Values.redis.addr | quote }}
- name: KVCS_REDIS_PASSWORD
  value: {{ $root.Values.redis.password | quote }}
- name: KVCS_REDIS_DB
  value: {{ $root.Values.redis.db | quote }}
- name: KVCS_GC_HIGH_WATERMARK
  value: {{ $nm.gc.highWatermark | quote }}
- name: KVCS_GC_LOW_WATERMARK
  value: {{ $nm.gc.lowWatermark | quote }}
- name: KVCS_GC_BATCH_SIZE
  value: {{ $nm.gc.batchSize | int64 | quote }}
- name: KVCS_GC_KEY_RATE_LIMIT
  value: {{ $nm.gc.keyRateLimit | int64 | quote }}
- name: KVCS_GC_BYTE_RATE_LIMIT
  value: {{ $nm.gc.byteRateLimit | int64 | quote }}
- name: KVCS_GC_CHECK_INTERVAL_SECONDS
  value: {{ $nm.gc.checkIntervalSeconds | int64 | quote }}
- name: KVCS_HEARTBEAT_INTERVAL_SECONDS
  value: {{ $nm.heartbeatIntervalSeconds | int64 | quote }}
- name: KVCS_TASKS_POLL_INTERVAL_SECONDS
  value: {{ $nm.tasks.pollIntervalSeconds | int64 | quote }}
- name: KVCS_ADMIN_SOCKET
  value: {{ printf "%s/node-manager.sock" $socketMount | quote }}
- name: KVCS_GRACE_PERIOD_SECONDS
  value: {{ $nm.gracePeriodSeconds | int64 | quote }}
- name: KVCS_NM_METRICS_ADDR
  value: ":{{ $nm.metricsPort }}"
- name: KVCS_NM_HEALTH_ADDR
  value: "0.0.0.0:{{ $nm.healthPort }}"
- name: KVCS_LOG_LEVEL
  value: {{ $root.Values.logLevel | quote }}
{{- end -}}
