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
        "install -m 644 {input:q} {output:q}"


rule build_metadata:
    """Correct and extend the v3 METADATA workbook; add version, methods and costs sheets."""
    input:
        script=f"{PREPROCESS}/build_metadata.py",
        reference="METADATA.xlsx",
        config="config.json",
        cost_parameters="cost_parameters.json",
    output:
        f"{DATA}/metadata/METADATA.xlsx",
    params:
        osm_snapshot=OSM_SNAPSHOT,
    shell:
        """
        python "{input.script}" \
            --reference "{input.reference}" \
            --config "{input.config}" \
            --cost-parameters "{input.cost_parameters}" \
            --osm-snapshot "{params.osm_snapshot}" \
            --output "{output}"
        """
