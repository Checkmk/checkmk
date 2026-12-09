load("@aspect_rules_py//py:defs.bzl", "py_library")
load("@cmk_requirements//:requirements.bzl", "requirement")
load("@rules_pkg//pkg:mappings.bzl", "pkg_attributes", "pkg_files", "pkg_mkdirs", "pkg_mklink", "strip_prefix")
load("//bazel/rules:doctest.bzl", "py_doc_test")
load("//bazel/rules:file_from_flag.bzl", "file_from_flag")
load("//bazel/rules:pkg.bzl", "pkg_tar")
load("//bazel/rules:replace_string_in_file.bzl", "replace_string_in_file")
load("//doc/documentation:defs.bzl", "package_docs")

package_docs(
    name = "docs",
    index = "docs/arch-comp-omd.rst",
    visibility = ["//doc/documentation:__pkg__"],
)

exports_files([
    "skel.permissions",
    "skel/.profile",
    "skel/.bashrc",
    "init_profile",
])

# Make it possible to replace OMD_VERSION by labels
replace_string_in_file(
    name = "omd_main_in",
    src = "omd.bin.py",
    out = "bin/omd_in",
    replace_dict = {
        "###OMD_VERSION###": "{CMK_VERSION}.{CMK_EDITION}",
    },
)

file_from_flag(
    name = "omd_main",
    src = "omd_main_in",
    out = "bin/omd",
    replace_labels = {
        "CMK_EDITION": "@cmk//edition",
        "CMK_VERSION": "@cmk//version",
    },
)

pkg_files(
    name = "omd_main_pkg",
    srcs = [":omd_main"],
    attributes = pkg_attributes(mode = "0755"),
    prefix = "bin",
)

# SUP-10161: our openssl is incompatible with some system executables on various sles15sp*
# SUP-26565: Getting an exception error when baking agent almalinux-9+
# SUP-26879: Wrap other tools commonly used by users that require linking to the system openssl
# SUP-30799: ssh-keygen fails with "OpenSSL version mismatch" on Ubuntu 22.04 (e.g. the Docker image)
# etc.
WRAPPED_EXECUTABLES = [
    "curl",
    "dig",
    "host",
    "journalctl",
    "nc",
    "nmap",
    "nslookup",
    "pdftoppm",
    "php",
    "php-cgi",
    "resolvectl",
    "rpm",
    "rpmbuild",
    "scp",
    "ssh",
    "ssh-keygen",
    "systemctl",
    "zypper",
]

[pkg_files(
    name = "wrapper_" + executable,
    srcs = ["use_system_openssl"],
    attributes = pkg_attributes(mode = "0755"),
    prefix = "bin",
    renames = {"use_system_openssl": executable},
) for executable in WRAPPED_EXECUTABLES]

genrule(
    name = "omd_man_gz",
    srcs = ["omd.8"],
    outs = ["omd.8.gz"],
    cmd = "gzip -n -f -c $(location omd.8) > $@",
)

pkg_files(
    name = "man",
    srcs = [":omd_man_gz"],
    prefix = "share/man/man8",
)

replace_string_in_file(
    name = "omd_init",
    src = "omd.init",
    out = "share/omd/omd.init",
    replace_dict = select({
        "@cmk//distro:sles": {"{DEFAULT_RUNLEVELS}": "2 3 5"},
        "//conditions:default": {"{DEFAULT_RUNLEVELS}": "2 3 4 5"},
    }),
)

pkg_files(
    name = "omd_init_pkg",
    srcs = [":omd_init"],
    attributes = pkg_attributes(mode = "0755"),
    prefix = "share/omd",
)

pkg_files(
    name = "omd_service",
    srcs = ["omd.service"],
    prefix = "share/omd",
)

# omd 2.x checks for this file in newer versions (werk 18891).
# Keep shipping it until omd 2.x is no longer supported.
pkg_files(
    name = "omd_security_werk_18891_flag",
    srcs = ["security-werk-18891.flag"],
    prefix = "share/omd",
)

pkg_files(
    name = "doc",
    srcs = [
        "COPYING",
        "README",
    ],
    prefix = "share/doc",
)

pkg_files(
    name = "lib",
    srcs = [
        "bash_completion",
        "init_profile",
    ],
    prefix = "lib/omd",
)

# Make it possible to replace OMD_VERSION by labels
replace_string_in_file(
    name = "restart_site_apache_in",
    src = "restart_site_apache",
    out = "lib/omd/restart_site_apache_in",
    replace_dict = {
        "###OMD_VERSION###": "{CMK_VERSION}.{CMK_EDITION}",
    },
)

file_from_flag(
    name = "restart_site_apache_omd_version",
    src = ":restart_site_apache_in",
    out = "lib/omd/restart_site_apache",
    replace_labels = {
        "CMK_EDITION": "@cmk//edition",
        "CMK_VERSION": "@cmk//version",
    },
)

# Make it possible to replace OMD_VERSION by labels
replace_string_in_file(
    name = "omd_site_user_py_in",
    src = "omd_site_user.py",
    out = "lib/omd/omd_site_user_in",
    replace_dict = {
        "###OMD_VERSION###": "{CMK_VERSION}.{CMK_EDITION}",
    },
)

file_from_flag(
    name = "omd_site_user_py_omd_version",
    src = ":omd_site_user_py_in",
    out = "lib/omd/omd_site_user",
    replace_labels = {
        "CMK_EDITION": "@cmk//edition",
        "CMK_VERSION": "@cmk//version",
    },
)

py_binary(
    name = "omd_site_user_py",
    srcs = ["omd_site_user.py"],
    main = "omd_site_user.py",
    deps = [":omdlib"],
)

pkg_files(
    name = "lib_755",
    srcs = [
        ":omd_site_user_py_omd_version",
        ":restart_site_apache_omd_version",
    ],
    attributes = pkg_attributes(mode = "0755"),
    prefix = "lib/omd",
)

pkg_files(
    name = "hooks",
    srcs = [
        "hooks/ADMIN_MAIL",
        "hooks/APACHE_MODE",
        "hooks/AUTOSTART",
        "hooks/CORE",
        "hooks/TMPFS",
    ],
    attributes = pkg_attributes(mode = "0644"),
    prefix = "lib/omd/hooks",
)

file_from_flag(
    name = "omdlib_init",
    src = "omdlib/__template_init__.py",
    out = "omdlib/__init__.py",
    replace_labels = {
        "CMK_EDITION": "@cmk//edition",
        "CMK_VERSION": "@cmk//version",
    },
)

py_library(
    name = "omdlib",
    srcs = [
        "omdlib/admin_mail.py",
        "omdlib/agent_receiver.py",
        "omdlib/args_site_user.py",
        "omdlib/automation_helper.py",
        "omdlib/autostart.py",
        "omdlib/backup.py",
        "omdlib/buffer.py",
        "omdlib/config_api.py",
        "omdlib/config_hooks.py",
        "omdlib/console.py",
        "omdlib/contexts.py",
        "omdlib/core.py",
        "omdlib/crash_reporting.py",
        "omdlib/dialog.py",
        "omdlib/finalize.py",
        "omdlib/flock.py",
        "omdlib/global_options.py",
        "omdlib/init_scripts.py",
        "omdlib/instance_id.py",
        "omdlib/jaeger.py",
        "omdlib/liveproxyd.py",
        "omdlib/livestatus.py",
        "omdlib/main.py",
        "omdlib/main_site_user.py",
        "omdlib/maps.py",
        "omdlib/mcp.py",
        "omdlib/mkeventd.py",
        "omdlib/multisite.py",
        "omdlib/nagvis.py",
        "omdlib/opentelemetry.py",
        "omdlib/options.py",
        "omdlib/options_legacy.py",
        "omdlib/package_manager.py",
        "omdlib/piggyback_hub.py",
        "omdlib/pnp4nagios.py",
        "omdlib/rabbitmq.py",
        "omdlib/restore.py",
        "omdlib/scripts.py",
        "omdlib/site_name.py",
        "omdlib/site_paths.py",
        "omdlib/site_user.py",
        "omdlib/sites.py",
        "omdlib/skel_permissions.py",
        "omdlib/system_apache.py",
        "omdlib/tmpfs.py",
        "omdlib/type_defs.py",
        "omdlib/update.py",
        "omdlib/update_check.py",
        "omdlib/user_processes.py",
        "omdlib/users_and_groups.py",
        "omdlib/utils.py",
        "omdlib/version.py",
        "omdlib/version_info.py",
        "omdlib/version_utils.py",
        "omdlib_init",
    ],
    imports = ["."],
    visibility = ["//:__subpackages__"],
    deps = [
        "//cmk/utils",
        "//packages/cmk-ccc:exceptions",
        "//packages/cmk-ccc:regex",
        "//packages/cmk-ccc:tar-archive",
        "//packages/cmk-ccc:tty",
        "//packages/cmk-ccc:version",
        "//packages/cmk-ccc:version-info",
        "//packages/cmk-crash:crash",
        "//packages/cmk-crypto",
        "//packages/cmk-schema-manager",
        requirement("psutil"),
    ],
)

py_doc_test(
    name = "doctest",
    srcs = [
        ":omdlib",
    ],
    env = {
        "PYTHONWARNINGS": "ignore",
    },
)

# Not shipped — only exists so that static analysis tools (ruff, mypy, …)
# and pytest can discover and check omd.bin.py via Bazel.
py_binary(
    name = "omd_bin_py",
    srcs = ["omd.bin.py"],
    imports = ["."],
    main = "omd.bin.py",
    visibility = ["//visibility:public"],
    deps = [":omdlib"],
)

pkg_files(
    name = "omdlib_pkg",
    srcs = [":omdlib"],
    prefix = "lib/python3.15/site-packages/omdlib",
)

pkg_files(
    name = "skel",
    srcs = [
        "skel/.bashrc",
        "skel/.profile",
        "skel/etc/apache/conf.d/auth.conf",
        "skel/etc/apache/conf.d/var_www.conf",
        "skel/etc/environment",
        "skel/etc/init.d/xinetd",
        "skel/etc/init-hooks.d/README",
        "skel/etc/init-hooks.d/sample-start-pre",
        "skel/etc/logrotate.d/agent-receiver",
        "skel/etc/logrotate.d/agent-registration",
        "skel/etc/logrotate.d/automation-helper",
        "skel/etc/logrotate.d/update",
        "skel/etc/logrotate.d/xinetd",
        "skel/etc/xinetd.conf",
    ],
    strip_prefix = strip_prefix.from_pkg(""),
)

pkg_mklink(
    name = "bash_completion_link",
    link_name = "skel/etc/bash_completion.d/bash_completion",
    target = "../../lib/omd/bash_completion",
)

pkg_mklink(
    name = "xinetd_link",
    link_name = "skel/etc/rc.d/90-xinetd",
    target = "../init.d/xinetd",
)

pkg_mkdirs(
    name = "empty_dirs",
    dirs = [
        "lib/omd/scripts/post-create",
        "skel/.restore_working_dir",
        "skel/etc/omd",
        "skel/etc/xinetd.d",
        "skel/local/bin",
        "skel/local/lib",
        "skel/local/lib/python3",
        "skel/local/lib/apache",
        "skel/local/lib/python",
        "skel/var/ssl",
        "skel/var/log",
        "skel/var/log/agent-receiver",
        "skel/tmp/lock",
        "skel/tmp/run",
    ],
)

pkg_tar(
    name = "omd",
    srcs = [
        ":bash_completion_link",
        ":doc",
        ":empty_dirs",
        ":hooks",
        ":lib",
        ":lib_755",
        ":man",
        ":omd_init_pkg",
        ":omd_main_pkg",
        ":omd_security_werk_18891_flag",
        ":omd_service",
        ":omdlib_pkg",
        ":skel",
        ":xinetd_link",
    ] + select({
        "@cmk//distro:incompatible-openssl": ["wrapper_" + executable for executable in WRAPPED_EXECUTABLES],
        "//conditions:default": [],
    }),
    stamp = 1,
    visibility = ["//omd:__pkg__"],
)

# Lets shellcheck see these scripts. Nothing depends on this target.
sh_library(
    name = "shell_scripts",
    srcs = [
        "omd.init",
        "use_system_openssl",
    ],
)
