"""Run reusable Task scripts against local CLI fixtures; never contacts a cluster."""
import json
import os
import re
from pathlib import Path
import subprocess
import tempfile
import unittest

import yaml

ROOT = Path(__file__).resolve().parents[2]
TASKS = ROOT / "konflux/tasks"


class ReusableTaskTests(unittest.TestCase):
    def run_task(self, name, env, commands):
        path = TASKS / name / "0.1" / (name + ".yaml")
        self.assertTrue(path.exists(), f"missing reusable product Task: {name}")
        task = yaml.safe_load(path.read_text())["spec"]
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            bindir = work / "bin"
            bindir.mkdir()
            for command, script in commands.items():
                executable = bindir / command
                executable.write_text("#!/bin/bash\nset -euo pipefail\n" + script)
                executable.chmod(0o755)
            script = task["steps"][0]["script"].replace("/tmp/otel-tests", str(work / "otel-tests"))
            for result in task.get("results", []):
                script = script.replace("$(results." + result["name"] + ".path)", str(work / result["name"]))
            # Tekton supplies parameter values in the step environment.
            values = {p["name"]: p.get("default", "") for p in task.get("params", [])}
            values.update(env)
            for name, value in values.items():
                script = script.replace("$(params." + name + ")", value)
            process = subprocess.run(["bash", "-c", script], cwd=work,
                                     env={**os.environ, **values, "PATH": str(bindir) + ":" + os.environ["PATH"],
                                          "FIXTURE_DIR": str(work)}, capture_output=True, text=True)
            outputs = {r["name"]: (work / r["name"]).read_text()
                       for r in task.get("results", []) if (work / r["name"]).is_file()}
            return process, outputs

    def ocp(self, desired, label):
        return self.run_task("resolve-ocp-version", {"FBC_FRAGMENT": "quay.io/test/fbc@sha256:123",
                                                    "OCP_VERSION": desired, "FBC_CONFIG": json.dumps({"config": {"Labels": {"com.redhat.fbc.openshift.version": label}}})},
                             {"skopeo": 'printf "%s" "$FBC_CONFIG"\n'})

    def test_all_extracted_tasks_have_resolvable_parameters_and_valid_shell(self):
        paths = sorted(TASKS.glob("*/0.1/*.yaml"))
        self.assertEqual(len(paths), 8)
        for path in paths:
            with self.subTest(task=path.parent.parent.name):
                document = yaml.safe_load(path.read_text())
                self.assertEqual(document["kind"], "Task")
                spec = document["spec"]
                declared = {p["name"] for p in spec.get("params", [])}
                referenced = set(re.findall(r"\$\(params\.([A-Za-z0-9_-]+)\)", path.read_text()))
                self.assertTrue(referenced <= declared, referenced - declared)
                for step in spec["steps"]:
                    result = subprocess.run(["bash", "-n"], input=step["script"], text=True, capture_output=True)
                    self.assertEqual(result.returncode, 0, result.stderr)

    def test_auto_uses_artifact_minor(self):
        process, outputs = self.ocp("auto", '["v4.22"]')
        self.assertEqual(process.returncode, 0, process.stderr)
        self.assertEqual(outputs, {"ocp-version": "4.22", "matches": "true"})

    def test_auto_rejects_ambiguous_or_invalid_artifact_versions(self):
        for label in ('["v4.14", "v4.22"]', '["not-an-ocp-version"]'):
            with self.subTest(label=label):
                process, outputs = self.ocp("auto", label)
                self.assertNotEqual(process.returncode, 0)
                self.assertNotEqual(outputs.get("matches"), "true")

    def test_explicit_version_mismatch_is_not_applicable(self):
        process, outputs = self.ocp("4.14", '["v4.22"]')
        self.assertEqual(process.returncode, 0, process.stderr)
        self.assertEqual(outputs, {"ocp-version": "4.22", "matches": "false"})

    def test_explicit_matching_version_is_applicable(self):
        process, outputs = self.ocp("4.22", '["v4.22"]')
        self.assertEqual(process.returncode, 0, process.stderr)
        self.assertEqual(outputs["matches"], "true")

    def e2e(self, fail_at="0", git_exit="0"):
        return self.run_task("opentelemetry-e2e-tests", {
            "OTEL_TESTS_BRANCH": "b" * 40, "SKIP_TESTS": "", "OTEL_NAMESPACE": "opentelemetry-operator-system",
            "clusterCredentialsSecretRef": "fixture", "CHAINSAW_FAIL_AT": fail_at, "GIT_EXIT": git_exit,
        }, {
            "git": 'if [ "$GIT_EXIT" != 0 ]; then exit "$GIT_EXIT"; fi\nif [ "$1" = clone ]; then mkdir -p "$3"; fi\n',
            "oc": '''case "$*" in
              *"get clusterversion"*) echo 4.22.0 ;;
              *"get subscription"*) echo opentelemetry-operator.v0.158.0-3 ;;
              *"get deployment"*) echo True ;;
              *) exit 0 ;;
            esac
            ''',
            "chainsaw": '''n=0
            if [ -f "$FIXTURE_DIR/count" ]; then n=$(cat "$FIXTURE_DIR/count"); fi
            n=$((n + 1)); echo "$n" > "$FIXTURE_DIR/count"
            if [ "$n" = "$CHAINSAW_FAIL_AT" ]; then exit 17; fi
            ''',
            "sleep": 'exit 0\n',
        })

    def test_real_e2e_script_reports_success_after_all_groups(self):
        process, outputs = self.e2e()
        self.assertEqual(process.returncode, 0, process.stdout + process.stderr)
        report = json.loads(outputs["TEST_OUTPUT"])
        self.assertEqual((report["result"], report["successes"], report["failures"]), ("SUCCESS", 1, 0))

    def test_real_e2e_script_propagates_each_chainsaw_failure(self):
        for group in ("1", "2", "3"):
            with self.subTest(group=group):
                process, outputs = self.e2e(fail_at=group)
                self.assertNotEqual(process.returncode, 0)
                report = json.loads(outputs["TEST_OUTPUT"])
                self.assertEqual((report["result"], report["successes"], report["failures"]), ("FAILURE", 0, 1))

    def test_real_e2e_script_fails_on_source_checkout_error(self):
        process, outputs = self.e2e(git_exit="19")
        self.assertNotEqual(process.returncode, 0)
        self.assertEqual(json.loads(outputs["TEST_OUTPUT"])["result"], "FAILURE")

    def test_resolve_release_reads_pinned_operator_and_collector_sources(self):
        operator_revision, collector_revision = "a" * 40, "c" * 40
        process, outputs = self.run_task("resolve-release", {
            "APPLICATION_NAME": "fbc-rhosdt-0-158", "FBC_FRAGMENT": "quay.io/test/fbc@sha256:123",
            "TESTS_BRANCH_OVERRIDE": "", "RHOSDT_VERSION_OVERRIDE": "",
            "TESTS_REVISION_OVERRIDE": operator_revision, "COLLECTOR_REVISION_OVERRIDE": collector_revision,
        }, {
            "curl": '''case "${@: -1}" in
              https://raw.githubusercontent.com/openshift/open-telemetry-opentelemetry-operator/aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa/versions.txt)
                printf 'operator=0.158.0\\nopentelemetry-collector=0.158.0\\ntargetallocator=0.158.0\\n' ;;
              https://raw.githubusercontent.com/openshift/redhat-opentelemetry-collector/cccccccccccccccccccccccccccccccccccccccc/manifest.yaml)
                printf 'dist:\\n  version: 0.158.0\\n' ;;
              *) echo "unexpected mutable source: ${@: -1}" >&2; exit 1 ;;
            esac
            ''',
            "oc": '''for arg in "$@"; do
              case "$arg" in /configs/:*) mkdir -p "${arg#/configs/:}/opentelemetry-product" ;; esac
            done
            ''',
            "opm": '''echo '{"schema":"olm.channel","name":"stable","entries":[{"name":"opentelemetry-operator.v0.158.0-3"}]}'
            ''',
            "yq": "cat >/dev/null; echo 0.158.0\n",
        })
        self.assertEqual(process.returncode, 0, process.stdout + process.stderr)
        self.assertEqual(outputs["tests-branch"], operator_revision)
        self.assertEqual(outputs["csv-name"], "opentelemetry-operator.v0.158.0-3")


if __name__ == "__main__":
    unittest.main()
