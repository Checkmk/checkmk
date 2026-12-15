#!groovy

// Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
// This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
// conditions defined in the file COPYING, which is part of this source code package.

/// file: build-cmk-helm.groovy

// Package the chart after the same Bazel checks used by local contributors.
// Publishing remains separate, like the existing container image pipeline.
void main() {
    dir(checkout_dir) {
        inside_container() {
            stage("Verify Kubernetes chart") {
                sh("./deploy/helm/verify.sh");
            }
            stage("Archive Kubernetes chart") {
                sh("mkdir -p artifacts && cp bazel-bin/deploy/helm/checkmk-*.tgz artifacts/");
                archiveArtifacts(
                    artifacts: "artifacts/checkmk-*.tgz",
                    fingerprint: true,
                );
            }
        }
    }
}

return this;
