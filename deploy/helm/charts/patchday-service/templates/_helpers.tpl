{{- define "svc.labels" -}}
app: {{ .Values.name }}
app.kubernetes.io/name: {{ .Values.name }}
app.kubernetes.io/part-of: patchday
patchday.dev/environment: {{ .Values.environment | default "dev" }}
{{- end -}}
