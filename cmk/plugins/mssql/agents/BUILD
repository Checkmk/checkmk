exports_files(
    [
        "mssql.vbs",
    ],
    visibility = ["//agents/windows/plugins:__pkg__"],
)

filegroup(
    name = "files",
    srcs = glob(
        ["*"],
        exclude = ["BUILD"],
    ),
    visibility = ["//cmk/plugins:__pkg__"],
)
