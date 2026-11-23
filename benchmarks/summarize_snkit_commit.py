"""Compare captured 1.9/commit runs, with migration and cache checks separate."""

import csv
import json
import statistics
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np

ROOT = Path("results/snkit-commit-evaluation")


def load(path):
    return json.loads(Path(path).read_text())


def median(data, size, operation):
    rows = [
        r for r in data["runs"] if r["size"] == size and r["operation"] == operation
    ]
    assert rows and all(r["status"] == "ok" for r in rows)
    return statistics.median(r["operation_seconds"] for r in rows)


def main():
    old = {
        name: load(f"results/snkit-benchmark/{name}.json")
        for name in ("synthetic", "angola-prefix", "topology-100k")
    }
    new = {name: load(ROOT / f"legacy-{name}.json") for name in old}
    rows = []
    for name, data in old.items():
        assert (
            data["environment"]["benchmark_sha256"]
            == new[name]["environment"]["benchmark_sha256"]
        )
        for size, operation in sorted(
            {
                (r["size"], r["operation"])
                for r in data["runs"]
                if r["operation"].startswith("snkit_")
            }
        ):
            a, b = median(data, size, operation), median(new[name], size, operation)
            rows.append(
                {
                    "suite": name,
                    "size": size,
                    "operation": operation,
                    "snkit_1_9_seconds": a,
                    "commit_compat_seconds": b,
                    "ratio_old_over_new": a / b,
                }
            )
    with (ROOT / "comparison.csv").open("w", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)
    native = load(ROOT / "new-api.json")
    assert all(r["status"] == "ok" for r in native["runs"])
    components = load(ROOT / "component-equivalence.json")
    assert components["passed"]
    cases = [
        (
            "100,800 edges · geometry-only endpoint lookup",
            ["snkit 1.9 compatibility API", "commit compatibility API"],
            [
                median(old["topology-100k"], 225, "snkit_topology"),
                median(new["topology-100k"], 225, "snkit_topology"),
            ],
        ),
        (
            "120 ways → 7,080 pieces · geometry-only splitting",
            ["snkit 1.9 compatibility API", "commit compatibility API"],
            [
                median(old["synthetic"], 60, "snkit_split"),
                median(new["synthetic"], 60, "snkit_split"),
            ],
        ),
        (
            "11,000 edges / 1,100 components · API choice matters",
            [
                "snkit 1.9 legacy labeller",
                "commit legacy labeller",
                "commit new API + string-ID conversion",
            ],
            [
                median(old["synthetic"], 1000, "snkit_components"),
                median(new["synthetic"], 1000, "snkit_components"),
                median(native, 1000, "label_components"),
            ],
        ),
        (
            "Full 2.27M-edge published graph · one observation each",
            ["previous local mapped-NetworkX helper", "snkit array-backed adapter"],
            [
                components["baseline_operation_seconds"],
                components["snkit_operation_seconds"],
            ],
        ),
    ]
    fig, axes = plt.subplots(4, 1, figsize=(11, 11), layout="constrained")
    for ax, (title, labels, values) in zip(axes, cases):
        y = np.arange(len(values))
        colors = (
            ["#697b88", "#b0752e"]
            if len(values) == 2
            else ["#697b88", "#b0752e", "#007f86"]
        )
        if title.startswith("Full"):
            colors = ["#697b88", "#007f86"]
        ax.barh(y, values, color=colors)
        ax.set_yticks(y, labels)
        ax.invert_yaxis()
        ax.set_xscale("log")
        ax.set_xlim(0.001, 100)
        for pos, value in zip(y, values):
            ax.text(value * 1.08, pos, f"{value:.3f} s", va="center")
        ax.set_title(title, loc="left", fontsize=11)
        ax.grid(axis="x", alpha=0.2)
        ax.set_xlabel("Operation wall time (s, log scale); setup and checks excluded")
    fig.suptitle(
        "snkit 794b893 · measured improvements and remaining costs", fontsize=15
    )
    fig.supxlabel(
        "First three panels: median of 3 repetitions, one native thread. Full graph: one call per implementation.\nDifferent panels measure different operations; these are not whole-workflow speedups.",
        fontsize=9,
    )
    fig.savefig(
        ROOT / "comparison.png", dpi=180, bbox_inches="tight", facecolor="white"
    )
    fig.savefig(ROOT / "comparison.pdf", bbox_inches="tight", facecolor="white")
    plt.close(fig)
    summary = {
        "commit": "794b8935055b094b4ec961dcfbd412eae3dee0a1",
        "legacy_benchmark_checks": sum(len(d["runs"]) for d in new.values()),
        "new_api_benchmark_checks": len(native["runs"]),
        "compatibility_comparisons": rows,
        "component_equivalence": components,
        "osm_equivalence": load(ROOT / "osm-sample-equivalence.json"),
        "semantics": load(ROOT / "semantics.json"),
        "sparse_ids": load(ROOT / "sparse-id-gap.json"),
        "equal_measure_named_cuts": load(ROOT / "equal-measure-reproducer.json"),
        "zero_length_cache_audit": load(ROOT / "zero-length-gap-audit.json"),
        "osm_batch": load(ROOT / "osm-batch.json"),
    }
    (ROOT / "summary.json").write_text(json.dumps(summary, indent=2) + "\n")
    html = """<!doctype html><html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>snkit commit evaluation</title>
<style>body{font-family:var(--font-sans,system-ui);color:var(--foreground,#172b32);margin:0;line-height:1.5}h1{font-size:23px}img{width:100%;height:auto}p{max-width:86ch}a{color:var(--primary,#007f86)}.muted{color:var(--muted-foreground,#50636b);font-size:13px}</style>
<h1>snkit commit evaluation</h1><p>Commit <code>794b8935055b094b4ec961dcfbd412eae3dee0a1</code> is installed project-locally as <code>2.0.0a1</code>. Production splitting, component traversal and nearest-edge linking now delegate to snkit. Source-specific OSM ingestion, country attribution, routing policy and file output remain application adapters.</p>
<img src="comparison.png" alt="Four logarithmic timing charts comparing snkit 1.9, the pinned commit and the migrated application adapter">
<p><b>Correctness:</b> 87 compatibility benchmark repetitions and 45 new-API repetitions passed. Full published-road component and ID digests match. A 2,000-way OSM sample matches all 6,406 edge and 6,910 node IDs, attributes and geometry WKB; only negligible floating-point length differences remain. Serial and spawned-worker outputs match.</p>
<p><b>Unresolved source-order corner case:</b> distinct cuts with the same edge measure can be ordered by internal node position, changing the positive segment's endpoint when only the node-table order changes. The importer now guards that ambiguity instead of retaining a second splitter or silently changing connectivity. <code>benchmarks/reproduce_snkit_equal_measure.py</code> reproduces it. A scan of all 37.65M cached pieces found no interior discontinuities, but cannot exclude discarded runs at way starts/ends.</p>
<p><b>Other remaining library/API gaps:</b> legacy <code>add_component_ids</code> retains its scan loop; the new API is needed. The tiled geometry constructor merges coincident endpoints and has no source-reference cut input. Tiled component labelling requires dense IDs: raw OSM identifiers need remapping first. In-memory labelling still incurs geometry/layout conversion and higher memory than the previous local helper.</p>
<p><b>Application costs:</b> PBF reference counting, country joins/partitioning, selection/routing and serialization are not removed by the library upgrade. Changing the shared-reference cache from Python objects to an int64 array reduced the observed sample CLI time from about 18.2 to 2.7 seconds and peak self RSS from about 2.72 to 0.67 GiB; this includes setup and is an application-cache improvement, not a kernel speedup.</p>
<p class="muted">The full continental pipeline was not rebuilt or retimed. Existing package artifacts retain their earlier build provenance. Full-graph measurements load only ID/endpoint/geometry columns, exclude loading time, and report self peak RSS including inputs. The snkit component adapter used about 4.06 GiB versus 3.17 GiB for the previous helper. Tests use one Rayon thread; thread budgets and native-safe spawning are configured in the workflow.</p>
<p>Files: <a href="comparison.csv">comparison CSV</a> · <a href="summary.json">evidence and limits</a> · <a href="comparison.pdf">PDF</a> · <a href="comparison.png">PNG</a>. Detailed notes: <code>docs/snkit-794b893-evaluation.txt</code>.</p></html>"""
    (ROOT / "report.html").write_text(html)
    chart = """<!doctype html><html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>snkit commit timing comparison</title>
<style>body{font-family:var(--font-sans,system-ui);color:var(--foreground,#172b32);margin:0;line-height:1.5}img{width:100%;height:auto}p{font-size:13px;color:var(--muted-foreground,#50636b)}</style>
<img src="comparison.png" alt="Four timing charts comparing snkit 1.9, pinned compatibility functions and the new API">
<p>Measured with one Rayon thread. First three panels use medians of three repetitions; the full published-road graph has one observation per implementation. Setup is excluded; values from different panels are not additive or end-to-end speedups. Ordinary-case timing checks pass; the separate equal-measure named-cut reproducer remains unresolved and is guarded in the importer.</p></html>"""
    (ROOT / "chart.html").write_text(chart)
    print("Wrote commit evaluation summary, charts and report.")


if __name__ == "__main__":
    main()
