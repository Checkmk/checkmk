#!groovy

/// file: agent_boms.groovy

/// Creates the bills of materials of what the agents bring to monitored hosts, each
/// published as a pseudo edition next to the site's BOMs:
///
///   check-mk-windows-agent-python-<version>-bill-of-materials.json
///   check-mk-agent-updater-<version>-bill-of-materials.json
///   check-mk-agent-controller-<version>-bill-of-materials.json
///   check-mk-mk-sql-<version>-bill-of-materials.json
///
/// In 2.4 the Windows agent's python-3.cab comes from winagt-build-modules and the
/// agent updater from build-linux-agent-updater, so both are read after
/// provide_agent_binaries() put them into the checkout. The dependencyscanner's
/// windows_cab and pyinstaller types check them against what
/// agents/modules/windows/python_cab_libraries.yml and
/// non-free/cmk-update-agent/agent_updater_components.yml declare, and list their
/// components.
///
/// The Rust binaries cmk-agent-ctl and mk-sql are built with cargo in other jobs.
/// cargo tree lists the crates they link, from packages/host/Cargo.lock, and the
/// dependencyscanner's cargo_tree type turns the lists into BOMs.

// The cargo packages of the Rust binaries, by the name of their BOM
def rust_binaries() {
    return ["agent-controller": "cmk-agent-ctl", "mk-sql": "mk-sql"];
}

// The names of the BOMs' root components, as in 2.5
def rust_root_names() {
    return ["agent-controller": "Checkmk agent controller", "mk-sql": "Checkmk mk-sql"];
}

// The targets packages/host/*/run (Linux) and run.ps1 (Windows) build for
def rust_targets() {
    return ["x86_64-unknown-linux-musl", "i686-pc-windows-msvc"];
}

def create(Map args) {
    // The build image has the Rust toolchain of packages/host/rust-toolchain.toml.
    inside_container() {
        rust_crate_lists(args.checkout_dir);
    }
    with_dependencyscanner(args.checkout_dir) {
        windows_agent_python(args.checkout_dir, args.cmk_version);
        agent_updater(args.checkout_dir, args.cmk_version);
        rust_binaries().each { bom_name, cargo_package ->
            rust_binary(args.checkout_dir, args.cmk_version, bom_name, cargo_package);
        }
    }
}


def with_dependencyscanner(checkout_dir, Closure body) {
    dir("${WORKSPACE}/dependencyscanner") {
        def scanner_image_tag = "dependencyscanner:agent-boms-${env.BUILD_ID}";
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
                    "-v ${checkout_dir}:${checkout_dir} -v ${WORKSPACE}:${WORKSPACE}"
                ) {
                    body();
                }
            }
        } finally {
            sh("docker image rm --force ${scanner_image_tag} || true");
        }
    }
}

def windows_agent_python(checkout_dir, cmk_version) {
    def scan_dir = "${WORKSPACE}/windows-agent-python-scan";
    def bom_path = "${checkout_dir}/omd/windows-agent-python-bill-of-materials.json";
    def cab_path = "${checkout_dir}/agents/windows/python-3.cab";

    sh("""
        set -e
        rm -rf '${scan_dir}'/*
        mkdir -p '${scan_dir}/python-3'
        cabextract -q -d '${scan_dir}/python-3' '${cab_path}'

        python3 -m dependencyscanner \
            --stage prod \
            --type windows_cab \
            --research_file researched_2.4.0_windows-agent-python.yml \
            --scanner_info windows_cab='${checkout_dir}/agents/modules/windows/python_cab_libraries.yml' \
            --license_cache license_cache_2.4.0.json \
            --name 'Checkmk Windows agent Python' \
            --version '${cmk_version}' \
            --outfile '${bom_path}' \
            '${scan_dir}'
    """);
}

def agent_updater(checkout_dir, cmk_version) {
    def scan_dir = "${WORKSPACE}/agent-updater-scan";
    def bom_path = "${checkout_dir}/omd/agent-updater-bill-of-materials.json";
    def updater_dir = "${checkout_dir}/non-free/cmk-update-agent";

    // Each binary next to the wheels it was built from, see the
    // dependencyscanner's pyinstaller type.
    sh("""
        set -e
        rm -rf '${scan_dir}'
        mkdir -p '${scan_dir}'
        cp '${updater_dir}/cmk-update-agent' '${updater_dir}/cmk-update-agent-32' '${scan_dir}/'
        cp -r '${updater_dir}/src/pip' '${scan_dir}/cmk-update-agent.wheels'
        cp -r '${updater_dir}/src/pip-32' '${scan_dir}/cmk-update-agent-32.wheels'

        python3 -m dependencyscanner \
            --stage prod \
            --type pyinstaller \
            --research_file researched_2.4.0_agent-updater.yml \
            --scanner_info pyinstaller='${updater_dir}/agent_updater_components.yml' \
            --license_cache license_cache_2.4.0.json \
            --name 'Checkmk agent updater' \
            --version '${cmk_version}' \
            --outfile '${bom_path}' \
            '${scan_dir}'
    """);
}

def rust_scan_dir(cargo_package) {
    return "${WORKSPACE}/rust-scan/${cargo_package}";
}

def rust_crate_lists(checkout_dir) {
    rust_binaries().values().each { cargo_package ->
        def scan_dir = rust_scan_dir(cargo_package);
        sh("rm -rf '${scan_dir}' && mkdir -p '${scan_dir}'");
        rust_targets().each { target ->
            // Only the normal edges end up in the binary. The vendored OpenSSL is
            // built by openssl-src, a build dependency: its line is added from the
            // build edges, see the dependencyscanner's cargo_tree type.
            dir("${checkout_dir}/packages/host") {
                sh("""
                    set -e
                    out='${scan_dir}/${cargo_package}.${target}.cargo-tree'
                    for edges in normal,no-proc-macro normal,build,no-proc-macro; do
                        cargo tree --locked --package '${cargo_package}' --target '${target}' \\
                            --edges "\${edges}" --prefix none --format '{p}' \\
                            > "\${out}.\${edges}"
                    done
                    cp "\${out}.normal,no-proc-macro" "\${out}"
                    { grep '^openssl-src ' "\${out}.normal,build,no-proc-macro" || true; } \\
                        | sort -u >> "\${out}"
                    rm "\${out}".normal,*
                """);
            }
        }
    }
}

def rust_binary(checkout_dir, cmk_version, bom_name, cargo_package) {
    sh("""
        python3 -m dependencyscanner \\
            --stage prod \\
            --type cargo_tree \\
            --research_file researched_2.4.0_agent-rust-binaries.yml \\
            --license_cache license_cache_2.4.0.json \\
            --name '${rust_root_names()[bom_name]}' \\
            --version '${cmk_version}' \\
            --outfile '${checkout_dir}/omd/${bom_name}-bill-of-materials.json' \\
            '${rust_scan_dir(cargo_package)}'
    """);
}

return this;
