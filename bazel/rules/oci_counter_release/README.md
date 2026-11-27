# oci_counter_release

`oci_counter_release` pushes a container image and gives it a version tag from a counter: `1.0.1`, `1.0.2`, `1.0.3`.
The tag has the form of semver (`X.Y.Z`), and the rule only increases `Z`.

- The newest version of the image is the highest version tag of its repository.
- The version before it is the next lower version tag.
  Inside one `X.Y` line, that is `X.Y.<Z-1>`.
- Two versions that the rule made one after the other have different content.

The counter has no file and no stamp.
The registry is its only store.

A package uses the rule by choice.
An image with a different version scheme does not load it.

## Usage

```starlark
load("//bazel/rules/oci_counter_release:defs.bzl", "oci_counter_release")

REPOSITORY = "registry.example/checkmk/cmk-my-service"

oci_push(
    name = "image_push",
    image = ":image",
    repository = REPOSITORY,
)

oci_counter_release(
    name = "image_release",
    digest = ":image.digest",
    push = ":image_push",
    repository = REPOSITORY,
)
```

```sh
bazel run <package>:image_release
```

The option `--repository` sends the image to another registry path.
The target accepts no other option.

```sh
bazel run <package>:image_release -- --repository localhost:5000/checkmk/cmk-my-service
```

The rule reads the login for the registry from the Docker configuration (`DOCKER_CONFIG`, or `~/.docker/config.json`).

## What a run does

1. It runs `push`.
   The image is then in the registry, also when it gets no new version.
2. It lists the tags of the repository and takes the highest version.
   A version is a tag of three numbers, `X.Y.Z`, and the numbers compare from left to right.
   A tag of another form is not a version, for example `latest` or `1.2.0-rc1`.
3. It compares the digest of that tag with the digest of the image.
4. If they are the same, the image did not change, and the run adds no tag.
5. If they are different, it gives the image the tag `X.Y.<Z+1>`.
   The first version of a repository is `1.0.1`.

The run compares the image only with the highest version.
An image with the content of an older version gets a new number, so a revert is a new version.

A run stops with an error and adds no tag if the registry does not answer.

## Start a new line

The rule never changes `X` or `Y`.
To start a new line, give an image in the registry the tag `X.Y.0` by hand.
Examples are `1.1.0` and `2.0.0`.
The tag must be higher than each version in the repository.
The next changed image then gets `X.Y.1`.

```sh
crane tag registry.example/checkmk/cmk-my-service:1.0.7 1.1.0
```

## Limits

- Start one run at a time for one repository.
  Two runs at the same time can compute the same number.
  The later run then moves the tag to its image, and the image of the other run has no version.
- Do not delete the highest version tag.
  The counter then uses its number again.
- The registry must not let a push move a version tag.
  One run alone never moves one.
  The registry is the only guard against runs at the same time and against other clients.
- A version tag that a person sets too high stays the base of the counter until someone deletes it.
