{{- define "kvcs.selector" -}}
app.kubernetes.io/name: kvcs
app.kubernetes.io/instance: {{ .root.Release.Name | quote }}
app.kubernetes.io/component: {{ .component }}
{{- end -}}

{{- define "kvcs.image" -}}
{{- $image := .root.Values.image -}}
{{- if $image.repositoryPrefix -}}
{{- printf "%s/" (trimSuffix "/" $image.repositoryPrefix) -}}
{{- end -}}
{{- printf "kvcs-%s:%s" .component ($image.tag | default .root.Chart.AppVersion) -}}
{{- end -}}

{{- define "kvcs.redisEnv" -}}
- name: {{ .addressEnv }}
  value: {{ required "redis.address must be set to the external Redis host:port" .root.Values.redis.address | quote }}
{{- with .root.Values.redis.existingSecret }}
- name: KVCS_REDIS_PASSWORD
  valueFrom:
    secretKeyRef:
      name: {{ . | quote }}
      key: {{ $.root.Values.redis.passwordKey | quote }}
{{- end }}
{{- end -}}
