#!groovy

/// file: windows_agent_python_bom.groovy

/// Creates the bill of materials of the Windows agent's python-3.cab, which is
/// published as check-mk-windows-agent-python-<version>-bill-of-materials.json.
///
/// In 2.4 the CAB comes from the winagt-build-modules job, so it is read after
/// provide_agent_binaries() put it to agents/windows. The dependencyscanner's
/// windows_cab type reads the unpacked CAB and checks it against the native
/// libraries agents/modules/windows/python_cab_libraries.yml declares.

def create(Map args) {
    def scan_dir = "${WORKSPACE}/windows-agent-python-scan";
    def bom_path = "${args.checkout_dir}/omd/windows-agent-python-bill-of-materials.json";
    def cab_path = "${args.checkout_dir}/agents/windows/python-3.cab";

    sh("mkdir -p '${scan_dir}'");

    dir("${WORKSPACE}/dependencyscanner") {
        def scanner_image_tag = "dependencyscanner:windows-agent-python-${env.BUILD_ID}";
        try {
            checkout([
                $class: 'GitSCM',
                branches: [[name: 'refs/heads/master']],
                userRemoteConfigs: [
                    [
                        credentialsId: '058f09c4-21c9-49ae-b72b-0b9d2f465da6',
                        url: 'ssh://jenkins@review.lan.tribe29.com:29418/dependencyscanner'
                    ]
                ],
            ]);
            def scanner_image = docker.build(scanner_image_tag, "--tag ${scanner_image_tag} .");

            docker.withRegistry(DOCKER_REGISTRY, 'nexus') {
                scanner_image.inside(
                    "-v ${args.checkout_dir}:${args.checkout_dir} -v ${scan_dir}:${scan_dir}"
                ) {
                    sh("""
                        set -e
                        rm -rf '${scan_dir}'/*
                        mkdir -p '${scan_dir}/python-3'
                        cabextract -q -d '${scan_dir}/python-3' '${cab_path}'

                        python3 -m dependencyscanner \
                            --stage prod \
                            --type windows_cab \
                            --research_file researched_2.4.0_windows-agent-python.yml \
                            --scanner_info windows_cab='${args.checkout_dir}/agents/modules/windows/python_cab_libraries.yml' \
                            --license_cache license_cache_2.4.0.json \
                            --name 'Checkmk Windows agent Python' \
                            --version '${args.cmk_version}' \
                            --outfile '${bom_path}' \
                            '${scan_dir}'
                    """);
                }
            }
        } finally {
            sh("docker image rm --force ${scanner_image_tag} || true");
        }
    }
}

return this;
