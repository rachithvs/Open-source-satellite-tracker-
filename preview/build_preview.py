"""Build the single-file preview page from the catalogue (python preview/build_preview.py)."""
import json
import sys
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))
from satplat.catalogue import build_assets, load_missions  # noqa: E402

missions = load_missions(ROOT / "catalogue" / "missions")
orbits = yaml.safe_load((ROOT / "preview" / "orbits_illustrative.yaml").read_text())
assets = []
for a in build_assets(missions):
    o = dict(orbits.get(a.mission.id, {"alt": 700, "inc": 98}))
    if "geo_lon" in o:
        o = {"geo_lon": o["geo_lon"].get(a.name, 0.0)}
    m = a.mission
    assets.append({
        **a.summary(),
        "match": a.sat.match,
        "objectives": m.objectives, "website": m.website, "acquisition_plans": m.acquisition_plans,
        "modes": [{"ins": i.name, **md.model_dump()} for i in m.instruments for md in i.modes],
        "portals": [p.model_dump() for p in m.data.portals],
        "products": [p.model_dump() for p in m.data.products],
        "orbit": o, "mission_id": a.mission.id,
    })
template = (ROOT / "preview" / "template.html").read_text()
data = json.dumps(assets, separators=(",", ":")).replace("</", "<\\/")
web = ROOT / "web"
out = (template.replace("/*__CATALOGUE__*/[]", data)
       .replace("/*__PASSES_CSS__*/", (web / "passes-ui.css").read_text())
       .replace("/*__PASS_ENGINE__*/", (web / "pass-engine.js").read_text())
       .replace("/*__PASSES_UI__*/", (web / "passes-ui.js").read_text())
       .replace("/*__PLANNER_UI__*/", (web / "planner-ui.js").read_text())
       .replace("/*__ANALYTICS_UI__*/", (web / "analytics-ui.js").read_text())
       .replace("/*__PRESETS__*/{}", json.dumps(yaml.safe_load((ROOT / "catalogue" / "applications.yaml").read_text()))))
(ROOT / "preview" / "index.html").write_text(out)
print(f"wrote preview/index.html with {len(assets)} satellites ({len(out) // 1024} KB)")
