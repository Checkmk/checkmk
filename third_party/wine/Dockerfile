# Build environment for the from-source Wine build (create-archive): the
# AlmaLinux 8 base (glibc floor 2.28) plus the Wine 11 build toolchain and the
# AWS CLI used to publish the artifact. Keeping these deps in an image of their
# own avoids bloating the shared AlmaLinux 8 build image, and baking them at
# image-build time (inherently root) avoids needing root when the build itself
# runs.
#
# Built with kaniko by buildscripts/scripts/build-wine-builder-image.groovy
# and pushed to Harbor; the Wine build runs in the image pinned in
# builder-image.txt, never in a fresh build of this file. The base is pinned
# by digest in Harbor too (AlmaLinux 8.10, the digest of IMAGE_ALMALINUX_8).
#
# The PE (WoW64) side is cross-compiled with clang + lld + llvm-dlltool against
# the mingw-w64 sysroot; the distro mingw-w64 GCC (7.2.0) is too old for Wine
# 11's PE code, so mingw-gcc is intentionally not installed (Wine's configure
# auto-selects clang when it is absent).
FROM int-registry.lan.checkmk.net/ci-wine/almalinux:8.10@sha256:7ed7027a094d1519f1cabb5e85bc9b66967722e0b570fadfe8285dda4e4c8efb

RUN yum -y install epel-release && \
    yum -y --enablerepo=powertools install \
    gcc gcc-c++ make flex bison curl xz tar unzip patch findutils perl \
    clang lld llvm \
    mingw64-binutils mingw32-binutils \
    mingw64-headers mingw64-crt mingw32-headers mingw32-crt \
    freetype-devel fontconfig-devel gnutls-devel gettext-devel \
    libX11-devel libXext-devel libXcursor-devel libXi-devel libXrandr-devel \
    libXrender-devel libXinerama-devel libXcomposite-devel libXfixes-devel \
    libxcb-devel && \
    yum clean all

# build_wine.sh publishes the artifact to the CI binary-artifacts S3 bucket.
# buildscripts/infrastructure/build-nodes/scripts/install-aws-cli.sh is
# Ubuntu-only, so install the same pinned AWS CLI v2 release here.
ARG AWS_CLI_VERSION=2.11.9
RUN curl -sSfL "https://awscli.amazonaws.com/awscli-exe-linux-x86_64-${AWS_CLI_VERSION}.zip" -o /tmp/awscliv2.zip && \
    unzip -q /tmp/awscliv2.zip -d /tmp && \
    /tmp/aws/install --update && \
    rm -rf /tmp/aws /tmp/awscliv2.zip && \
    aws --version
