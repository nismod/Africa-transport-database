"""Assemble rebuilt layers and tables using the filenames of Zenodo v3."""

import re


rule package_file:
    input:
        lambda wildcards: PACKAGE_INPUTS[wildcards.filename],
    output:
        f"{DATA}/zenodo/next/{{filename}}",
    wildcard_constraints:
        filename="(?:" + "|".join(re.escape(name) for name in PACKAGE_INPUTS) + ")",
    shell:
        "cp {input:q} {output:q}"
