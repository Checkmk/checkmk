#!groovy

/// file: build-wine-from-source.groovy

/// Build Wine from source and publish the tarball pinned by
/// @wine_linux_x86_64 to the CI binary-artifacts S3 bucket. This replaces the
/// third-party prebuilt Kron4ek binary with our own from-source build.
///
/// The Wine version and its source checksum are pinned in
/// third_party/wine/{create-archive,wine.sha256}. Bump them there in a commit,
/// then trigger this job manually to publish the new binaries and update the
/// sha256/URLs in bazel/module/wnx_repositories.bzl.
///
/// The toolchain is the builder image pinned by digest in
/// third_party/wine/builder-image.txt (Harbor, built by
/// build-wine-builder-image.groovy, FROM AlmaLinux 8 for the glibc floor
/// 2.28). The build runs in a pod of its own with that image as a container:
/// a pod template fixed in Jenkins would need updating with every new pin.
/// The pod is nested in the job's, and takes over its settings.
///
/// Credentials:
///     registry-harbor-ci-wine (pull secret in the jobs namespace) -> pulls
///         the builder image
///     aws_ci_binary_artifacts_access_key -> AWS_ACCESS_KEY_ID
///     aws_ci_binary_artifacts_secret_key -> AWS_SECRET_ACCESS_KEY

void main() {
    def builder_image = readFile("${checkout_dir}/third_party/wine/builder-image.txt").trim();

    // The nested pod has a workspace of its own: hand it what the build reads.
    dir("${checkout_dir}") {
        stash(
            name: "wine-recipe",
            includes: "buildscripts/scripts/build_wine.sh,third_party/wine/**");
    }

    podTemplate(
        // Not inherited from the job's pod: unnamed, it is the first cloud.
        cloud: "Klaus",
        // Fresh per build and used by one node() only, see CMK-36601.
        instanceCap: 1,
        yaml: """\
            |apiVersion: v1
            |kind: Pod
            |spec:
            |  imagePullSecrets:
            |  - name: registry-harbor-ci-wine
            |  containers:
            |  - name: wine-builder
            |    image: "${builder_image}"
            |    command: ["sleep"]
            |    args: ["9999999"]
            |    resources:
            |      requests:
            |        cpu: "4"
            |        memory: "8G"
            |      limits:
            |        cpu: "8"
            |        memory: "16G"
            |""".stripMargin(),
    ) {
        node(POD_LABEL) {
            container("wine-builder") {
                unstash("wine-recipe");
                withEnv([
                    "AWS_DEFAULT_REGION=eu-central-1",
                    "AWS_BUCKET_NAME=ci-binary-artifacts-710145618630-eu-central-1-an",
                ]) {
                    withCredentials([
                        string(
                            credentialsId: 'aws_ci_binary_artifacts_access_key',
                            variable: 'AWS_ACCESS_KEY_ID'),
                        string(
                            credentialsId: 'aws_ci_binary_artifacts_secret_key',
                            variable: 'AWS_SECRET_ACCESS_KEY'),
                    ]) {
                        sh("buildscripts/scripts/build_wine.sh");
                    }
                }
            }
        }
    }
}

return this;
