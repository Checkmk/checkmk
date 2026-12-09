load("//bazel/rules:local_archive.bzl", "local_archive")

def httplib_workspace():
    version_str = "0.63.0"
    local_archive(
        name = "httplib",
        src = "//:omd/packages/httplib/cpp-httplib-" + version_str + ".tar.gz",
        sha256 = "44ab42e16926e95f7641d286bc90d739ab1c16886114d7cc5bc7a9f905c5edf8",
        strip_prefix = "cpp-httplib-" + version_str,
        build_file = "//:omd/packages/httplib/BUILD",
    )
