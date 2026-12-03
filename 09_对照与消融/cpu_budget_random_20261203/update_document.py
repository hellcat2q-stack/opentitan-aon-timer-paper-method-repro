"""Update only the source document's 17test section after formal audit passes.

Run with the bundled Python, task-local matplotlib on PYTHONPATH, and a local
snapshot of the six original evidence folders plus the new formal evidence.
"""
import argparse
from copy import deepcopy
import csv
from datetime import datetime
import hashlib
import json
import math
from pathlib import Path
import shutil
from zipfile import ZipFile

from lxml import etree as ET
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt

METHODS = ["Full", "NoIncrementalRefill", "NoRuntimePenalty", "RandomSelection", "SequenceUCBOnly", "ClusterUCBOnly"]
COLORS = ["#C62C36", "#2574B5", "#D28713", "#69727D", "#8654B4", "#168B83"]
STYLES = ["-", (0, (6, 2)), (0, (3, 2)), ":", "-.", (0, (5, 2, 1, 2))]
MARKERS = ["o", "s", "^", "D", "v", "P"]
NS = {"w": "http://schemas.openxmlformats.org/wordprocessingml/2006/main",
      "a": "http://schemas.openxmlformats.org/drawingml/2006/main",
      "r": "http://schemas.openxmlformats.org/officeDocument/2006/relationships"}
INITIAL = 508 / 4507 * 100


def read(path): return json.loads(Path(path).read_text(encoding="utf-8"))
def sha(path): return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def rows(path):
    with Path(path).open(encoding="utf8", newline="") as handle: return list(csv.DictReader(handle))


def replace_text(element, value):
    nodes = element.xpath(".//w:t", namespaces=NS)
    if not nodes:
        run = element.find("w:r", NS)
        if run is None: run = ET.SubElement(element, "{" + NS["w"] + "}r")
        nodes = [ET.SubElement(run, "{" + NS["w"] + "}t")]
    nodes[0].text = value
    for node in nodes[1:]: node.text = ""


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--source", type=Path, required=True)
    p.add_argument("--reference", type=Path, required=True)
    p.add_argument("--random", type=Path, required=True)
    p.add_argument("--output-dir", type=Path, required=True)
    args = p.parse_args()
    out = args.output_dir
    out.mkdir(exist_ok=True, parents=True)
    random_dir = args.random
    for name in ("audit.json", "raw_uvm_audit.json", "union_audit.json", "budget_union_audit.json", "cpu_budget_audit.json", "input_comparison.json"):
        assert read(random_dir / name)["status"] == "pass", name
    endpoint = read(random_dir / "cpu_budget_audit.json")
    full = read(args.reference / "Full/summary.json")
    assert endpoint["full_reference_summary_sha256"] == sha(args.reference / "Full/summary.json")
    target = full["accumulated_simulator_cpu_seconds_all_attempts"]
    assert math.isclose(target, endpoint["cpu_budget_seconds"], abs_tol=1e-8)
    random_summary = read(random_dir / "summary.json")
    assert random_summary["failed"] == random_summary["retried"] == 0
    data, source_hashes = {}, {}
    for method in METHODS:
        folder = args.reference / method
        summary = read(folder / "summary.json")
        for name in ("audit.json", "raw_uvm_audit.json", "union_audit.json"):
            assert read(folder / name)["status"] == "pass"
        curve = rows(random_dir / "budget_coverage_curve.csv") if method == "RandomSelection" else rows(folder / "coverage_curve.csv")
        assert curve
        assert all(float(a["coverage_percent"]) <= float(b["coverage_percent"]) for a, b in zip(curve, curve[1:]))
        if method == "RandomSelection":
            assert len(curve) == endpoint["budget_prefix_completed"]
            assert int(curve[-1]["covered_bins"]) == endpoint["budget_covered_bins"]
            assert float(curve[-1]["accumulated_simulator_cpu_seconds"]) <= target
        else:
            assert len(curve) == summary["completed"] == 1000
        data[method] = {"curve": curve, "summary": summary}
        source_hashes[method] = {name: sha(folder / name) for name in ("summary.json", "coverage_curve.csv")}
    source_hashes["new_random"] = {path.name: sha(path) for path in random_dir.iterdir() if path.is_file()}

    plt.rcParams.update({"font.family": "Microsoft YaHei", "axes.unicode_minus": False,
                         "font.size": 12, "axes.labelsize": 13, "axes.titlesize": 14,
                         "xtick.labelsize": 11, "ytick.labelsize": 11,
                         "savefig.facecolor": "white", "axes.edgecolor": "#666666"})

    def plot(field, filename):
        cpu_plot = field.startswith("accumulated")
        fig, axes = plt.subplots(2, 1, figsize=(9.5, 7.8 if cpu_plot else 8.5), sharex=True,
                                 gridspec_kw={"height_ratios": [1, 1.18]})
        fig.subplots_adjust(left=.10, right=.96, top=.89, bottom=.19 if cpu_plot else .215, hspace=.29)
        fig.suptitle("17-test  相同 CPU 预算对照" if cpu_plot else "17-test  覆盖率随墙钟时间变化", fontsize=17, y=.98)
        label = "累计仿真 CPU 时间（小时）" if cpu_plot else "墙钟时间（小时）"
        for method, color, style, marker in zip(METHODS, COLORS, STYLES, MARKERS):
            curve = data[method]["curve"]
            # Other methods retain their original end, with only the displayed
            # window restricted for CPU comparison. No new feedback is invented.
            if cpu_plot: curve = [r for r in curve if float(r[field]) <= target + 1e-8]
            x = [0] + [float(r[field]) / 3600 for r in curve]
            y = [INITIAL] + [float(r["coverage_percent"]) for r in curve]
            if cpu_plot and (method in ("Full", "RandomSelection") or
                             float(data[method]["curve"][-1][field]) > target):
                x.append(target / 3600)
                y.append(y[-1])
            for ax in axes:
                ax.step(x, y, where="post", color=color, lw=2.7 if method == "Full" else 2,
                        linestyle=style, label=method, zorder=5 if method == "Full" else 3)
                # Only true original ends and the explicit common budget carry
                # end markers; viewport-cropped other methods get no end marker.
                original_end = float(data[method]["curve"][-1][field])
                if not cpu_plot or method in ("Full", "RandomSelection") or original_end <= target:
                    ax.plot(x[-1], y[-1], marker=marker, color=color, ms=6, clip_on=True,
                            zorder=7, linestyle="none")
        for ax in axes:
            ax.set_ylabel("功能覆盖率（%）", fontsize=14)
            ax.spines[["top", "right"]].set_visible(False)
            ax.grid(color="#DADDE2", linewidth=.6, alpha=.8)
            if cpu_plot:
                ax.set_xlim(0, target / 3600 + .8)
                ax.set_xticks([0, 10, 20, 30, 40, 50, target/3600],
                              ["0", "10", "20", "30", "40", "50", "63.596"])
                ax.axvline(target/3600, color="#333333", lw=1, ls="--", alpha=.6, clip_on=False)
            else: ax.set_xlim(left=0)
        axes[0].set(ylim=(0, 100), yticks=range(0, 101, 10))
        axes[0].set_title("全范围 0%至100%  每格 10 个百分点", loc="left", pad=9, fontsize=13)
        axes[0].axhspan(80, 95, color="#E8EDF2", alpha=.5, zorder=0)
        axes[1].set(ylim=(80, 95), yticks=range(80, 96))
        axes[1].set_title("高覆盖率区间放大 80%至95%  每格 1 个百分点", loc="left", pad=9, fontsize=13)
        axes[1].set_xlabel(label, fontsize=14)
        if cpu_plot:
            axes[0].annotate(f"共同终点 {target/3600:.3f} h", xy=(1, 1), xycoords="axes fraction",
                             xytext=(-4, 11), textcoords="offset points", ha="right", fontsize=10)
            for method, dy in (("Full", 5), ("RandomSelection", -16)):
                y = endpoint["budget_coverage_percent"] if method == "RandomSelection" else full["final_coverage_percent"]
                axes[0].annotate(f"{method}  {y:.2f}%", xy=(target/3600, y), xytext=(-9, dy),
                                 textcoords="offset points", ha="right", va="bottom", fontsize=10,
                                 color=COLORS[METHODS.index(method)],
                                 bbox={"facecolor": "white", "alpha": .8, "edgecolor": "none", "pad": 1})
        handles, labels = axes[0].get_legend_handles_labels()
        fig.legend(handles, labels, loc="lower center", bbox_to_anchor=(.54, .006), frameon=False,
                   ncol=2, fontsize=12, columnspacing=1.7, handlelength=3, labelspacing=.7)
        path = out / filename
        fig.savefig(path, dpi=250)
        fig.savefig(path.with_suffix(".svg"))
        plt.close(fig)
        return path

    wall_image = plot("wall_seconds", "17test_wall.png")
    cpu_image = plot("accumulated_simulator_cpu_seconds", "17test_cpu.png")
    with ZipFile(args.source) as z:
        members = {info.filename: (info, z.read(info.filename)) for info in z.infolist()}
    tree = ET.fromstring(members["word/document.xml"][1])
    body = tree.find("w:body", NS)
    before_prefix = [ET.tostring(e) for e in list(body)[:11]]
    assert "17 test" in "".join(body[11].xpath(".//w:t/text()", namespaces=NS))
    assert body[12].xpath(".//a:blip/@r:embed", namespaces=NS) == ["rId9"]
    assert body[17].xpath(".//a:blip/@r:embed", namespaces=NS) == ["rId10"]
    replace_text(body[13], "图 7  17-test 墙钟时间与覆盖率。Random 为本次按 Full CPU 预算重跑的预算内反馈，其他五种方法为原 1000 次结果；红线为 Full。")
    gap = full["final_coverage_percent"] - endpoint["budget_coverage_percent"]
    statement = (f"本次仅重跑 Random，预算为 Full 的 {target/3600:.6f} CPU 小时。"
                 f"同预算下 Full 为 {full['final_coverage_percent']:.2f}%，Random 为 {endpoint['budget_coverage_percent']:.2f}%，"
                 f"Full {'高' if gap >= 0 else '低'} {abs(gap):.2f} 个百分点。全部仿真均为 0 失败、0 重试；其他五种方法沿用已审计结果。")
    replace_text(body[14], statement)
    replace_text(body[18], "图 8  17-test 累计仿真 CPU 时间与覆盖率。以 63.596 小时为共同截止点，Full 与 Random 终点对齐；其他曲线仅截取显示窗口。下图放大 80%至95%，每格 1 个百分点。")
    # Keep the chart's width and typography; reduce excess vertical space so
    # the explicit budget note stays with its table on the same page.
    for extent in body[17].xpath(".//*[@cx and @cy]"):
        extent.set("cy", str(round(int(extent.get("cy")) * 7.8 / 8.5)))
    table = body[19]
    table_rows = table.findall("w:tr", NS)
    assert len(table_rows) == 6
    # Complete the already finished ClusterUCBOnly row using its original data.
    new_row = deepcopy(table_rows[-1])
    table.append(new_row)
    for index, method in enumerate(METHODS, start=1):
        row = table.findall("w:tr", NS)[index]
        s = data[method]["summary"]
        if method == "RandomSelection":
            values = [method, f"{endpoint['budget_prefix_completed']} 次", f"{endpoint['budget_coverage_percent']:.2f}%",
                      f"{endpoint['budget_prefix_wall_seconds']/3600:.2f}", f"{target/3600:.2f}*"]
        else:
            values = [method, "1000/1000", f"{s['final_coverage_percent']:.2f}%", f"{s['wall_seconds']/3600:.2f}",
                      f"{s['accumulated_simulator_cpu_seconds_all_attempts']/3600:.2f}"]
        for cell, value in zip(row.findall("w:tc", NS), values): replace_text(cell, value)
    replace_text(body[20],
        f"* Random 预算内为 {endpoint['budget_prefix_completed']} 次、{endpoint['budget_prefix_cpu_seconds']/3600:.6f} CPU 小时；"
        f"余 {endpoint['unspent_before_next_complete_feedback_seconds']:.2f} 秒保持最后覆盖率至共同终点。"
        f"含收尾实际 {endpoint['actual_completed_including_drain']} 次、{endpoint['actual_cpu_seconds_including_drain']/3600:.6f} CPU 小时，"
        f"额外 {endpoint['excluded_crossing_and_drain_feedback_count']} 次未计入同预算覆盖率。其他方法列原 1000 次终值。")
    for run in body[20].findall("w:r", NS):
        props = run.find("w:rPr", NS)
        if props is None: props = ET.SubElement(run, "{" + NS["w"] + "}rPr")
        for tag in ("sz", "szCs"):
            size = props.find("w:" + tag, NS)
            if size is None: size = ET.SubElement(props, "{" + NS["w"] + "}" + tag)
            size.set("{" + NS["w"] + "}val", "18")
    props = body[20].find("w:pPr", NS)
    if props is None: props = ET.SubElement(body[20], "{" + NS["w"] + "}pPr")
    spacing = props.find("w:spacing", NS)
    if spacing is None: spacing = ET.SubElement(props, "{" + NS["w"] + "}spacing")
    for name, value in (("before", "80"), ("after", "0"), ("line", "240"), ("lineRule", "auto")):
        spacing.set("{" + NS["w"] + "}" + name, value)
    assert before_prefix == [ET.tostring(e) for e in list(body)[:11]]
    changed = {"word/document.xml": ET.tostring(tree, encoding="UTF-8", xml_declaration=True, standalone=True),
               "word/media/image3.png": wall_image.read_bytes(), "word/media/image4.png": cpu_image.read_bytes()}
    # Preserve the original media for 4test, all styles, headers, relationships,
    # section sizes and every unrelated OOXML member byte-for-byte.
    candidate = out / args.source.name
    with ZipFile(candidate, "w") as z:
        for name, (info, value) in members.items(): z.writestr(info, changed.get(name, value))
    with ZipFile(candidate) as z:
        actual_changes = [name for name, (_, value) in members.items() if z.read(name) != value]
    assert set(actual_changes) == set(changed)
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    backup = args.source.with_name(args.source.stem + "_更新前备份_" + stamp + args.source.suffix)
    assert not backup.exists()
    shutil.copy2(args.source, backup)
    verification = {"source": str(args.source), "source_sha256": sha(args.source),
                    "backup": str(backup), "backup_sha256": sha(backup),
                    "candidate": str(candidate), "candidate_sha256": sha(candidate),
                    "changed_members": actual_changes, "four_test_body_and_media_unchanged": True,
                    "target_cpu_seconds": target, "full_minus_random_percentage_points": gap,
                    "budget_result": endpoint, "source_hashes": source_hashes,
                    "delivery_gate": "candidate must be rendered and visually reviewed before replacing desktop source"}
    (out / "document_update_audit.json").write_text(json.dumps(verification, indent=2, ensure_ascii=False), encoding="utf8")
    print(json.dumps({k:v for k,v in verification.items() if k != "source_hashes"}, ensure_ascii=False, indent=2))


if __name__ == "__main__": main()
