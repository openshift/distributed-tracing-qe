# Reusable RHOSDT FBC verification Tasks

These eight Tasks expose the product implementation of the DAST-off FBC E2E
Pipeline in `../integration-tests/opentelemetry-operator-e2e-test-fbc-pipeline.yaml`.
A tenant verification Pipeline can reference them with the Tekton git resolver and
combine them with Conforma Tasks in the same PipelineRun. Pin the resolver revision
to the reviewed commit that introduces these files. These are Task documents;
the existing Pipeline documents cannot be used as `taskRef` targets.

The existing E2E and upgrade Pipelines remain unchanged. Replacing their inline
specs with references, migrating upgrade tests, and adding the optional DAST Task
are follow-ups. Keeping these initial Tasks beside the original implementations
allows an independent composite-pipeline pilot without changing existing ITS runs.

## Composition interface

Use `konflux/tasks/<task>/0.1/<task>.yaml` as `pathInRepo`; each metadata name is
`rhosdt-fbc-<task>`. The table gives the required graph and values. Prefix the
Pipeline task names if needed; parameter and result names remain as shown.

| Task | Inputs and outputs | Ordering |
|---|---|---|
| `resolve-ocp-version` | `FBC_FRAGMENT`, `OCP_VERSION`; results `ocp-version`, `matches` | After the composite Pipeline's required policy checks |
| `resolve-release` | `APPLICATION_NAME`, `FBC_FRAGMENT`, `TESTS_BRANCH_OVERRIDE`, `RHOSDT_VERSION_OVERRIDE`; optional `TESTS_REVISION_OVERRIDE`, `COLLECTOR_REVISION_OVERRIDE`; results listed below | After OCP resolution, only when `matches=true` |
| `prepare-cluster-env` | `compute_node_type`, `hypershift_node_count`, `hosted_management_cluster`; result `env` | After release resolution |
| `add-stage-credentials` | `clusterCredentialsSecretRef`, `stageRegistrySecret` | After external provisioning |
| `install-operator-from-fbc` | `FBC_FRAGMENT`, `namespace`, `clusterCredentialsSecretRef` | After stage credentials |
| `check-opentelemetry-version` | `namespace`, `OPERATOR_VERSION`, `OPERATOR_OTEL_COLLECTOR_VERSION`, `OPERATOR_TARGETALLOCATOR_VERSION`, `OTEL_COLLECTOR_VERSION`, `clusterCredentialsSecretRef`, `stageRegistrySecret` | After installation |
| `operators-install` | `clusterCredentialsSecretRef` | After installation, may run alongside version checks |
| `opentelemetry-e2e-tests` | `OTEL_TESTS_BRANCH`, `SKIP_TESTS`, `OTEL_NAMESPACE`, `clusterCredentialsSecretRef`; result `TEST_OUTPUT` | After both version checks and dependent operators |

Guard every post-resolution product/provisioning task with `matches=true`.
`OCP_VERSION=auto` selects exactly one valid OCP minor from the artifact label and
fails on ambiguity. An explicit version preserves the original behavior: a
mismatch returns `matches=false`. A blocking composite Pipeline must treat skipped
required tests or a missing `TEST_OUTPUT` as failure, rather than accepting a
non-applicable target as test success.

`resolve-release` requires the actual application name `fbc-rhosdt-<major>-<minor>`.
It returns `art-version`, `tests-branch`, `operator-version`,
`operator-collector-version`, `operator-targetallocator-version`,
`collector-version`, `csv-name`, and `rhosdt-version`. Connect the first three
operator-related version results and `collector-version` to the corresponding
uppercase check-task parameters. Connect `tests-branch` to `OTEL_TESTS_BRANCH`.
This result contains the selected commit when `TESTS_REVISION_OVERRIDE` is set.
Pass empty strings for the two legacy override parameters when no override is
needed. For the E2E namespace use `opentelemetry-operator-system` and preserve the
existing Pipeline's `skip_tests` policy when setting `SKIP_TESTS`.

`FBC_FRAGMENT` must be the digest reference of the selected FBC component, not an
operator or bundle image. The caller should validate and select the component from
`SNAPSHOT`, then pass its image and the application explicitly. The existing
`konflux-ci/integration-examples/tasks/test_metadata.yaml` helper selects the image
using pod labels `appstudio.openshift.io/component` and
`appstudio.openshift.io/application`; a custom launcher cannot assume SNAPSHOT
alone supplies those labels.

## Provisioning, credentials, and architecture

Between environment preparation and stage credentials, reference
`openshift/konflux-tasks/tasks/provision-ephemeral-cluster/0.1/provision-ephemeral-cluster.yaml`
at a reviewed commit. Match the existing product Pipeline's provisioning contract:

- `ownerKind=PipelineRun`, `ownerName=$(context.pipelineRun.name)`,
  `ownerUid=$(context.pipelineRun.uid)` of the outer verification run;
- `workflow=hypershift-hostedcluster-workflow`, `clusterProfile=aws-konflux-prod`,
  `timeout=75m`, and `env` from `prepare-cluster-env`;
- `releases={"latest":{"release":{"channel":"stable","version":"<resolved ocp-version>","architecture":"multi"}}}`.

Pass its `secretRef` result to every `clusterCredentialsSecretRef`. The Secret
must contain `kubeconfig`. The stage registry Secret in the tenant must be a
Docker config JSON Secret with `.dockerconfigjson`; the existing default name is
`stage-registry-creds`. Set the stage-credential Task timeout to `30m`, as in the
existing Pipeline. DAST is excluded, so no RapiDAST/GCS Secret is needed.

Use the tenant's existing `konflux-integration-runner` service account, after
verifying its permissions to create/get TestPlatformCluster claims and read the
resulting credential and stage registry Secrets. The provisioning controller and
OpenShift CI infrastructure must be available in that tenant. These Tasks do not
create RBAC or tenant Secrets. The cluster claim is owned by the outer PipelineRun;
controller cleanup and the OpenShift CI lifetime remove the ephemeral cluster.
There is no new cleanup implementation in this extraction; deleting a completed
TaskRun is not the cluster-lifecycle contract.

Set the outer PipelineRun task pod template's node selector to
`kubernetes.io/arch: amd64` for **all** Tasks, including Conforma and provisioning.
HyperShift worker defaults remain `m5.2xlarge`, `3`, `hosted-mgmt2`; these are inputs
to environment preparation, not task-pod scheduling. The product implementation
explicitly inspects `linux/amd64` images. Product Tasks install cluster resources,
operators and CRDs on the disposable target cluster; these are real E2E tests.
The reusable installer omits the original Pipeline's kubeconfig log dump.

## Results and reproducibility

The E2E Task emits `TEST_OUTPUT` JSON containing `result`, `timestamp`,
`successes`, `failures`, and `warnings`. One success means the complete E2E suite
passed, not an individual test count. Any setup/checkout or Chainsaw group failure
exits nonzero and reports `FAILURE` when the shell exit trap can run. Pod startup,
missing Secret, timeout, cancellation, or abrupt termination may produce no result;
the outer Pipeline must fail closed on both TaskRun status and missing output.
OCP or release-resolution failure cannot produce a misleading final E2E success.

The product scripts are extracted with narrow additions: opt-in automatic OCP
selection; optional source revision overrides; a `TEST_IMAGE` parameter on the five
Tasks that use the product tool image; removal of credential logging; and strict
setup failure propagation plus result reporting in the final Task. Product setup,
version checks, dependency installation and test commands remain upstream owned.

For reproducible runs, set both source overrides to reviewed commit SHAs and set
`TEST_IMAGE` to a digest reference on each product-tool Task. The default remains
`quay.io/redhat-distributed-tracing-qe/konflux-e2e:latest` for compatibility. The
operator override selects both `versions.txt` and the cloned test source; the
collector override selects `manifest.yaml`. Without overrides, these are mutable
`rhosdt-<ART version>` branches, and an older FBC can fail when the branch's current
operator version no longer matches its stable channel head.

Remaining upstream inputs include the pinned Prometheus Operator `v0.94.1` CRD
URL, the live `redhat-operators` catalog/default channels for dependencies, and the
OpenShift stable minor release selected during provisioning. Pinning Task refs and
source commits does not freeze those inputs. The catalog is read directly from
the selected FBC digest; dependency installation and external test source access
require network access.

## Local checks

Run from the repository root with Python and PyYAML installed:

```sh
python3 -m unittest discover -s konflux/tests -v
```

The checks run the real Task shell scripts with local CLI fixtures for external
operations, validate parameter references, and syntax-check every extracted shell
script. They exercise automatic/explicit OCP applicability, pinned source reads,
success reporting, each Chainsaw group's failure, and checkout failure. They do
not create a cluster or validate live tenant RBAC, image pulls, or product tests.
