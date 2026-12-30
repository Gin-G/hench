{{/* Standard labels applied to every object */}}
{{- define "hench.labels" -}}
app: {{ .Values.app.name }}
group: {{ .Values.app.group }}
helm.sh/chart: {{ .Chart.Name }}-{{ .Chart.Version }}
app.kubernetes.io/managed-by: {{ .Release.Service }}
app.kubernetes.io/instance: {{ .Release.Name }}
{{- end -}}

{{/* CNPG cluster name + the secret it produces for the app role */}}
{{- define "hench.cnpgClusterName" -}}
{{ .Values.app.name }}-cnpg
{{- end -}}

{{- define "hench.cnpgAppSecret" -}}
{{ include "hench.cnpgClusterName" . }}-app
{{- end -}}

{{- define "hench.configSecret" -}}
{{ .Values.app.name }}-config
{{- end -}}

{{- define "hench.longmontSecret" -}}
{{ .Values.app.name }}-longmont
{{- end -}}

{{- define "hench.accessSecret" -}}
{{ .Values.app.name }}-access
{{- end -}}

{{- define "hench.googleSecret" -}}
{{ .Values.app.name }}-google
{{- end -}}

{{- define "hench.basicAuthSecret" -}}
{{ .Values.app.name }}-basicauth
{{- end -}}

{{/*
Backend container env, shared by the API Deployment, its alembic init
container, and the sync CronJob. DATABASE_URL comes from the CNPG app secret;
Plaid + Fernet secrets come from the ESO-managed config secret.
*/}}
{{- define "hench.backendEnv" -}}
- name: DATABASE_URL
  valueFrom:
    secretKeyRef:
      name: {{ include "hench.cnpgAppSecret" . }}
      key: uri
- name: PLAID_CLIENT_ID
  valueFrom:
    secretKeyRef:
      name: {{ include "hench.configSecret" . }}
      key: PLAID_CLIENT_ID
- name: PLAID_SECRET
  valueFrom:
    secretKeyRef:
      name: {{ include "hench.configSecret" . }}
      key: PLAID_SECRET
- name: FERNET_KEY
  valueFrom:
    secretKeyRef:
      name: {{ include "hench.configSecret" . }}
      key: FERNET_KEY
- name: PLAID_ENV
  value: {{ .Values.backend.env.PLAID_ENV | quote }}
- name: PLAID_PRODUCTS
  value: {{ .Values.backend.env.PLAID_PRODUCTS | quote }}
{{- with .Values.backend.env.PLAID_ADDITIONAL_CONSENTED_PRODUCTS }}
- name: PLAID_ADDITIONAL_CONSENTED_PRODUCTS
  value: {{ . | quote }}
{{- end }}
- name: PLAID_COUNTRY_CODES
  value: {{ .Values.backend.env.PLAID_COUNTRY_CODES | quote }}
# Where banks with their own login page send the browser back to. Must match an
# allowed redirect URI in the Plaid dashboard exactly (no trailing slash).
- name: PLAID_REDIRECT_URI
  value: {{ printf "https://%s" .Values.frontend.fqdn | quote }}
- name: PLAID_WEBHOOK_URL
  value: {{ printf "https://%s/api/webhook" .Values.frontend.fqdn | quote }}
- name: CORS_ORIGINS
  value: {{ printf "[\"https://%s\"]" .Values.frontend.fqdn | quote }}
- name: CF_ACCESS_TEAM_DOMAIN
  value: {{ required "cfAccess.teamDomain is required" .Values.cfAccess.teamDomain | quote }}
- name: CF_ACCESS_AUD
  value: {{ required "cfAccess.aud is required: copy the AUD tag from the hench Access application" .Values.cfAccess.aud | quote }}
# From OpenBao (templates/access-externalsecret.yaml). Not optional: without
# it nobody could sign in, so the pod waits for the secret instead.
- name: CF_ACCESS_ALLOWED_EMAILS
  valueFrom:
    secretKeyRef:
      name: {{ include "hench.accessSecret" . }}
      key: allowed_emails
- name: HENCH_OWNER_EMAIL
  valueFrom:
    secretKeyRef:
      name: {{ include "hench.accessSecret" . }}
      key: owner
      optional: true
{{- if .Values.longmont.enabled }}
# Optional so the pods still start if the Longmont secret has not synced; the
# utility fetch then reports itself unconfigured instead.
- name: LONGMONT_USERNAME
  valueFrom:
    secretKeyRef:
      name: {{ include "hench.longmontSecret" . }}
      key: LONGMONT_USERNAME
      optional: true
- name: LONGMONT_PASSWORD
  valueFrom:
    secretKeyRef:
      name: {{ include "hench.longmontSecret" . }}
      key: LONGMONT_PASSWORD
      optional: true
{{- end }}
{{- if .Values.google.enabled }}
# Optional for the same reason: without them Gmail sources report themselves
# unconfigured and the rest of the app is unaffected.
- name: GOOGLE_CLIENT_ID
  valueFrom:
    secretKeyRef:
      name: {{ include "hench.googleSecret" . }}
      key: GOOGLE_CLIENT_ID
      optional: true
- name: GOOGLE_CLIENT_SECRET
  valueFrom:
    secretKeyRef:
      name: {{ include "hench.googleSecret" . }}
      key: GOOGLE_CLIENT_SECRET
      optional: true
- name: GOOGLE_REDIRECT_URI
  value: {{ printf "https://%s/api/oauth/google/callback" .Values.frontend.fqdn | quote }}
{{- end }}
# Per-user data keys, wrapped by OpenBao Transit (see backend app/keys.py).
# The pod logs in with its service account token via Kubernetes auth.
- name: OPENBAO_ADDR
  value: {{ required "openbao.addr is required" .Values.openbao.addr | quote }}
- name: OPENBAO_TRANSIT_MOUNT
  value: {{ .Values.openbao.transitMount | quote }}
- name: OPENBAO_KEY_PREFIX
  value: {{ .Values.openbao.keyPrefix | quote }}
- name: OPENBAO_K8S_ROLE
  value: {{ .Values.openbao.k8sRole | quote }}
- name: OPENBAO_K8S_MOUNT
  value: {{ .Values.openbao.k8sMount | quote }}
- name: HENCH_APP_URL
  value: {{ printf "https://%s" .Values.frontend.fqdn | quote }}
{{- if .Values.ntfy.enabled }}
# Budget alerts: published in-cluster, subscribed to at the public address.
- name: NTFY_URL
  value: {{ printf "http://%s-ntfy.%s.svc.cluster.local" .Values.app.name .Release.Namespace | quote }}
- name: NTFY_PUBLIC_URL
  value: {{ printf "https://%s" .Values.ntfy.fqdn | quote }}
- name: NTFY_TOKEN
  valueFrom:
    secretKeyRef:
      name: {{ .Values.app.name }}-ntfy
      key: NTFY_TOKEN
      optional: true
{{- end }}
- name: LOG_LEVEL
  value: {{ .Values.backend.env.LOG_LEVEL | quote }}
- name: HOST
  value: "0.0.0.0"
- name: PORT
  value: {{ .Values.backend.port | quote }}
{{- end -}}
