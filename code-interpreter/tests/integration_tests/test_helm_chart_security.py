"""Render the Helm chart and check its access controls. Skipped without helm.

The admission policy CEL is checked against a live cluster (see the chart
README); these tests check what the chart renders and that the policy stays in
step with the pods that the Kubernetes executor builds.
"""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path
from typing import Any, Final
from unittest.mock import MagicMock

import pytest
import yaml  # type: ignore[import-untyped]

from app.services.executor_kubernetes import ExecutorPodSettings, KubernetesExecutor

CHART: Final[Path] = Path(__file__).resolve().parents[3] / "kubernetes" / "code-interpreter"
VAP_API: Final[str] = "admissionregistration.k8s.io/v1/ValidatingAdmissionPolicy"
SA_MOUNT_PATH: Final[str] = "/var/run/secrets/kubernetes.io/serviceaccount"

pytestmark = pytest.mark.skipif(shutil.which("helm") is None, reason="helm is not installed")


def _render(*sets: str, api_versions: tuple[str, ...] = (VAP_API,)) -> list[dict[str, Any]]:
    args = ["helm", "template", "t", str(CHART), "--namespace", "onyx"]
    for api in api_versions:
        args += ["--api-versions", api]
    for value in sets:
        args += ["--set", value]
    rendered = subprocess.run(args, check=True, capture_output=True, text=True).stdout
    return [doc for doc in yaml.safe_load_all(rendered) if doc]


def _one(docs: list[dict[str, Any]], kind: str, name_suffix: str = "") -> dict[str, Any]:
    matches = [d for d in docs if d["kind"] == kind and d["metadata"]["name"].endswith(name_suffix)]
    assert len(matches) == 1, f"expected one {kind} ending in {name_suffix!r}, got {matches}"
    return matches[0]


def _policy_text(docs: list[dict[str, Any]]) -> str:
    """All CEL expressions of the policy, with whitespace collapsed."""
    spec = _one(docs, "ValidatingAdmissionPolicy")["spec"]
    parts = [*spec["matchConditions"], *spec["variables"], *spec["validations"]]
    return " ".join(" ".join(p["expression"] for p in parts).split())


def _executor_pod(lockdown: bool, image: str) -> dict[str, Any]:
    inst = KubernetesExecutor.__new__(KubernetesExecutor)
    inst.v1 = MagicMock()
    inst.namespace = "onyx"
    inst.image = image
    inst.service_account = ""
    inst.net_admin_lockdown = lockdown
    inst.owner_reference = None
    inst.pod_settings = ExecutorPodSettings()
    pod = inst._create_pod_manifest(
        pod_name="code-exec-abc",
        command=["sleep", "60"],
        labels={"app": "code-interpreter", "component": "executor"},
    )
    return {"spec": pod.spec, "labels": pod.metadata.labels}


def test_admission_policy_is_bound_to_the_service_account() -> None:
    docs = _render()
    policy = _one(docs, "ValidatingAdmissionPolicy")
    binding = _one(docs, "ValidatingAdmissionPolicyBinding")

    assert binding["spec"]["policyName"] == policy["metadata"]["name"]
    assert binding["spec"]["validationActions"] == ["Deny"]
    assert policy["spec"]["failurePolicy"] == "Fail"
    (condition,) = policy["spec"]["matchConditions"]
    assert "system:serviceaccount:onyx:t-code-interpreter" in condition["expression"]


def test_admission_policy_matches_the_executor_pod_template() -> None:
    image = "registry.example/python-executor-sci:1.2.3"
    text = _policy_text(_render(f"codeInterpreter.kubernetesExecutor.image={image}"))
    pod = _executor_pod(lockdown=True, image=image)

    (lockdown,) = pod["spec"].init_containers
    assert all(c.image == image for c in [*pod["spec"].containers, lockdown])
    assert f'"{image}"' in text
    assert lockdown.name == "network-lockdown"
    command = ", ".join(f"'{part}'" for part in lockdown.command)
    assert f"[{command}]" in text
    assert pod["spec"].automount_service_account_token is False
    assert pod["labels"] == {"app": "code-interpreter", "component": "executor"}


def test_admission_policy_default_image_and_no_lockdown() -> None:
    text = _policy_text(_render("codeInterpreter.kubernetesExecutor.netAdminLockdown=false"))

    assert '"onyxdotapp/python-executor-sci"' in text
    assert "network-lockdown'" not in text.replace("c.name == 'network-lockdown'", "")
    assert _executor_pod(lockdown=False, image="x")["spec"].init_containers is None


def test_admission_policy_is_skipped_without_the_api() -> None:
    docs = _render(api_versions=())
    assert not [d for d in docs if d["kind"].startswith("ValidatingAdmissionPolicy")]
    docs = _render("executorAdmissionPolicy.enabled=false")
    assert not [d for d in docs if d["kind"].startswith("ValidatingAdmissionPolicy")]


def test_service_pod_gets_a_short_lived_token_only() -> None:
    docs = _render()
    pod = _one(docs, "Deployment")["spec"]["template"]["spec"]
    assert pod["automountServiceAccountToken"] is False
    assert _one(docs, "ServiceAccount")["automountServiceAccountToken"] is False

    (volume,) = [v for v in pod["volumes"] if v["name"] == "kube-api-access"]
    token = volume["projected"]["sources"][0]["serviceAccountToken"]
    assert token == {"path": "token", "expirationSeconds": 600}
    (mount,) = [m for m in pod["containers"][0]["volumeMounts"] if m["name"] == "kube-api-access"]
    assert mount == {"name": "kube-api-access", "mountPath": SA_MOUNT_PATH, "readOnly": True}


def test_automount_true_restores_the_default_token() -> None:
    pod = _one(_render("serviceAccount.automount=true"), "Deployment")["spec"]["template"]["spec"]
    assert pod["automountServiceAccountToken"] is True
    assert not [v for v in pod.get("volumes") or [] if v["name"] == "kube-api-access"]


def test_role_is_limited_to_the_executor_namespace() -> None:
    docs = _render("codeInterpreter.kubernetesExecutor.namespace=sandbox")
    role = _one(docs, "Role")
    assert role["metadata"]["namespace"] == "sandbox"
    assert _one(docs, "RoleBinding")["metadata"]["namespace"] == "sandbox"
    verbs = {r["resources"][0]: r["verbs"] for r in role["rules"]}
    assert verbs == {"pods": ["create", "get", "list", "delete"], "pods/exec": ["create", "get"]}

    same_ns = _one(_render(), "Role")["rules"]
    (deployments,) = [r for r in same_ns if r["resources"] == ["deployments"]]
    assert deployments["resourceNames"] == ["t-code-interpreter"]


def test_api_network_policy_allows_only_onyx_clients() -> None:
    docs = _render()
    policy = _one(docs, "NetworkPolicy", "t-code-interpreter")["spec"]
    assert policy["policyTypes"] == ["Ingress"]
    (rule,) = policy["ingress"]
    assert rule["ports"] == [{"protocol": "TCP", "port": 8000}]
    assert rule["from"] == [
        {"podSelector": {"matchLabels": {"app": "api-server"}}},
        {"podSelector": {"matchLabels": {"app": "slack-bot"}}},
    ]

    executor = _one(docs, "NetworkPolicy", "-executor")["spec"]
    assert executor["policyTypes"] == ["Ingress", "Egress"]
    assert executor["ingress"] == [] and executor["egress"] == []


def test_api_network_policy_can_be_turned_off() -> None:
    docs = _render("networkPolicy.enabled=false")
    names = [d["metadata"]["name"] for d in docs if d["kind"] == "NetworkPolicy"]
    assert names == ["t-code-interpreter-executor"]
