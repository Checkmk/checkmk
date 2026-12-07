load("@bazel_tools//tools/build_defs/repo:http.bzl", "http_archive")
load("//:bazel_variables.bzl", "UPSTREAM_MIRROR_URL")

def redis_workspace():
    version_str = "8.6.3"
    filename = "redis-" + version_str + ".tar.gz"
    http_archive(
        name = "redis",
        urls = [
            "https://download.redis.io/releases/" + filename,
            UPSTREAM_MIRROR_URL + filename,
        ],
        sha256 = "9f54d4458c52be5472cdd1347d737f1d488b520fc3d0911cba47302de8d836e2",
        build_file = "@omd_packages//omd/packages/redis:BUILD.redis.bazel",
        strip_prefix = "redis-" + version_str,
    )
