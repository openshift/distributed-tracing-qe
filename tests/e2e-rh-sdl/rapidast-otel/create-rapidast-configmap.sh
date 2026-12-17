#!/bin/bash
set -eo pipefail

otel_token=$(oc create token privileged-sa -n rapidast-otel)

# RapiDAST scans one OpenAPI document per run, and the scan of the opentelemetry.io group sends about 170,000 requests to
# the API server, so it takes as long as they take to get there: from a cluster far from its API server it runs past the
# assert timeout. The job scans each served version of each kind of the group in a pod of its own, all at the same time:
# a scan reads the OpenAPI document of its version and excludes the paths of the other kinds.
rapidast_config() {
  local short_name=$1 api_version=$2 other_kinds=$3
  cat <<EOF
config:
  configVersion: 6
  googleCloudStorage:
    keyFile: "/etc/gcs/sa-key"
    bucketName: "secaut-bucket"
    directory: "rhosdt/${RHOSDT_VERSION}/otel"
  results:
    exclusions:
      enabled: True
      rules:
        - name: "Filter unauthorized responses on operator APIs"
          description: "Exclude 401 unauthorized responses which are expected for operator API endpoints"
          cel_expression: '.result.webResponse.statusCode == 401'
        - name: "Filter forbidden responses on operator APIs"
          description: "Exclude 403 forbidden responses which are expected for operator API endpoints"
          cel_expression: '.result.webResponse.statusCode == 403'
        - name: "Filter operator API discovery false positives"
          description: "Exclude common false positives from operator API discovery scans"
          cel_expression: '.result.ruleId in ["10015", "10027", "10096", "10024", "10054"]'

application:
  shortName: "${short_name}"
  url: "https://kubernetes.default.svc"

general:
  authentication:
    type: "http_header"
    parameters:
      name: "Authorization"
      value: "Bearer ${otel_token}"
  container:
    type: "none"

scanners:
  zap:
    apiScan:
      apis:
        apiUrl: "https://kubernetes.default.svc/openapi/v3/apis/opentelemetry.io/${api_version}"
$(if [ -n "${other_kinds}" ]; then
  printf '    urls:\n      excludes:\n        - %s\n' "'.*/(${other_kinds})([/?].*)?'"
fi)
    passiveScan:
      disabledRules: "2"
    activeScan:
      policy: "Operator-scan"
    miscOptions:
      enableUI: False
      updateAddons: True
      memMaxHeap: "2048m"
      additionalAddons: "openapi,authentication"
EOF
}

# One line per kind of the group, from its CRD: the plural, then each version it is served in. Operator 0.164.0 and
# later serve OpenTelemetryCollector only as v1beta1, so the scans follow the CRDs of the cluster.
kinds=$(oc get crd -o jsonpath='{range .items[?(@.spec.group=="opentelemetry.io")]}{.spec.names.plural}{range .spec.versions[?(@.served==true)]}{" "}{.name}{end}{"\n"}{end}' | sort)
plurals=$(echo "${kinds}" | cut -d' ' -f1)

data=""
scans=0
while read -r plural versions; do
  [ -n "${plural}" ] || continue
  other_kinds=$(echo "${plurals}" | awk -v kind="${plural}" '$0 != kind' | paste -sd'|' -)
  for version in ${versions}; do
    echo "Scan ${scans}: ${plural} ${version}"
    data+="  scan-${scans}.yaml: |
$(rapidast_config "otel-${version}-${plural}" "${version}" "${other_kinds}" | sed 's/^/    /')
"
    scans=$((scans + 1))
  done
done <<< "${kinds}"

# The job runs a pod for each scan, the pod with index N runs scan-N.yaml
max_scans=$(sed -n 's/^  completions: *//p' rapidast-job.yaml)
if [ -z "${max_scans}" ]; then
  echo "No completions found in rapidast-job.yaml"
  exit 1
fi
if [ "${scans}" -eq 0 ]; then
  echo "No CRD of the opentelemetry.io group found, is the operator installed?"
  exit 1
fi
if [ "${scans}" -gt "${max_scans}" ]; then
  echo "${scans} scans but rapidast-job.yaml runs ${max_scans} pods, raise its completions and parallelism and the succeeded count of assert-rapidast-job.yaml to ${scans}"
  exit 1
fi

# Create the ConfigMap
oc -n rapidast-otel create -f - <<EOF
apiVersion: v1
kind: ConfigMap
metadata:
  name: rapidast-configmap
  namespace: rapidast-otel
data:
${data}
EOF
