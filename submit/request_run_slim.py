#!/usr/bin/env python3
"""Prepare slim customized NanoAOD jobs."""

import request_run as submission


def main() -> None:
    args = submission.make_parser(__doc__).parse_args()
    directory, _, mode = submission.read_sample(args)
    proxy = submission.generate_x509up()
    records = submission.input_records(args, directory, proxy)
    submission.write_jdl(args, records, proxy, mode,
                         executable=submission.SUBMIT / f"run-{mode}-2024-slim.sh",
                         product="CustomizedNanoAOD-slim", suffix="_slim", label="slim")


if __name__ == "__main__":
    submission.cli(main)
