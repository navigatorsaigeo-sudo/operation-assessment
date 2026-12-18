#!/usr/bin/env python3
"""Write Graphviz decision trees from the agriculture rule database."""

from pathlib import Path
import shutil
import subprocess
import yaml

BASE = Path(__file__).resolve().parent
RULES = yaml.safe_load((BASE / "rules.yaml").read_text(encoding="utf-8"))
OUT = BASE / "trees"
OUT.mkdir(exist_ok=True)


def esc(value: str) -> str:
    return str(value).replace('"', '\\"')


def render(name: str, dot: str) -> None:
    path = OUT / f"{name}.dot"
    path.write_text(dot, encoding="utf-8")
    if shutil.which("dot"):
        subprocess.run(["dot", "-Tpng", str(path), "-o", str(path.with_suffix(".png"))], check=True)


UNIVERSAL = """digraph G {
rankdir=TB; graph [pad=0.3,nodesep=0.3,ranksep=0.45];
node [shape=box,style="rounded",fontname="Arial",fontsize=10];
edge [fontname="Arial",fontsize=9];
start [label="Forecast + crop/phase/farm context"];
derive [label="Derive Tmax, THI, dew spread, depletion, supply ratio, waterlogging"];
single [label="For each component and hazard:\\nH = 0-100\\nR = phase susceptibility x H / 100"];
compound [label="Compound C = max(R) + lambda x mean(secondary R)\\nDrought and dry soil are not double-counted\\nTHI replaces the dairy heat-humidity pair"];
score [label="Composite = 0.70 x controlling + 0.30 x background"];
hard [shape=diamond,label="Direct or hard rule triggered?"];
stop [shape=octagon,label="CRITICAL / EMERGENCY"];
final [shape=diamond,label="Score band"];
norm [label="0-19 NORMAL"];
mon [label="20-39 MONITOR"];
cau [label="40-59 CAUTION / PREPARE"];
res [label="60-79 MITIGATE / RESTRICT"];
crit [label="80-100 CRITICAL / EMERGENCY"];
report [label="Return H, S, R, C, confidence, action"];
start->derive->single->compound->score->hard;
hard->stop [label="Critical"];
hard->final [label="No"];
final->norm; final->mon; final->cau; final->res; final->crit;
stop->report; norm->report; mon->report; cau->report; res->report; crit->report;
}
"""
render("00_universal_decision_tree", UNIVERSAL)

for index, (cid, cfg) in enumerate(RULES["components"].items(), 1):
    compounds = "\\n".join(
        f"{rule['id']}: {' + '.join(rule['hazards'])} ({rule['interaction']})"
        for rule in cfg.get("compound_rules", [])
    ) or "None"
    directs = "\\n".join(rule["id"] for rule in cfg.get("context_rules", [])) or "None"
    dot = f"""digraph G {{
rankdir=TB; graph [pad=0.3,nodesep=0.25,ranksep=0.4];
node [shape=box,style="rounded",fontname="Arial",fontsize=9];
edge [fontname="Arial",fontsize=8];
input [label="{esc(cfg['name'])}\\nForecast + crop/phase/farm context"];
single [label="Score every hazard, then phase susceptibility"];
comp [label="Compounds\\n{esc(compounds)}"];
direct [label="Direct rules\\n{esc(directs)}"];
hard [shape=diamond,label="Critical rule?"];
stop [shape=octagon,label="CRITICAL / EMERGENCY"];
calc [label="Control, background, composite, then decision band"];
report [label="Report all scores, confidence, and the action"];
input->single->comp->direct->hard;
hard->stop [label="Yes"];
hard->calc [label="No"];
calc->report; stop->report;
}}
"""
    render(f"{index:02d}_{cid}", dot)
print(f"Wrote {len(RULES['components']) + 1} trees in {OUT}")
