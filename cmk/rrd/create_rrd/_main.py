#!/usr/bin/env python3
# Copyright (C) 2025 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.


from .. import RRDConfig, RRDCreator, RRDInterface, RRDPaths


def create_rrd(rrd_interface: RRDInterface, rrd_paths: RRDPaths) -> None:
    RRDCreator(rrd_interface, rrd_paths, input_fd=0, output_fd=1).create_rrds_keepalive(
        lambda hostname: RRDConfig(hostname, rrd_paths.omd_root)
    )
