# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

load("@aspect_rules_py//py:defs.bzl", "py_library")
load("@cmk_requirements//:requirements.bzl", "requirement")
load("//bazel/rules:py_cmk_test.bzl", "py_cmk_test")

filegroup(
    name = "chart",
    srcs = glob(["checkmk/**"]),
)

sh_library(
    name = "scripts",
    srcs = [
        "checkmk.sh",
        "checkmk/files/agent.sh",
        "checkmk/files/health.sh",
        "checkmk/files/tuning.sh",
        "deploy.sh",
        "recovery-test.sh",
        "smoke.sh",
        "verify.sh",
    ],
)

py_library(
    name = "bootstrap",
    srcs = [
        "checkmk/files/bootstrap.py",
        "operations.py",
    ],
)

py_cmk_test(
    name = "unit",
    srcs = glob(["tests/test_*.py"]),
    data = [
        "checkmk.sh",
        "deploy.sh",
        "operations.py",
        ":chart",
        "@helm_linux_amd64//:helm",
    ],
    env = {"HELM": "$(rootpath @helm_linux_amd64//:helm)"},
    deps = [
        ":bootstrap",
        requirement("pyyaml"),
    ],
)

genrule(
    name = "package",
    srcs = [":chart"],
    outs = ["checkmk-0.2.0.tgz"],
    cmd = "$(location @helm_linux_amd64//:helm) lint deploy/helm/checkmk --set admin.existingSecret=admin && " +
          "$(location @helm_linux_amd64//:helm) package deploy/helm/checkmk --destination $(@D)",
    tools = ["@helm_linux_amd64//:helm"],
)
