#!/usr/bin/env python3
"""Build ui/playground.html from ui/playground_template.html.

The playground uses the report's own styles and chart code (HTML_CSS and CHART_JS in
buy_vs_rent.py), so the two always look the same. Run after changing either file."""
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scripts"))
import buy_vs_rent as b  # noqa: E402

tpl = open(os.path.join(ROOT, "ui", "playground_template.html"), encoding="utf-8").read()
out = tpl.replace("{{CSS}}", b.HTML_CSS).replace("{{CHART_JS}}", b.CHART_JS)
open(os.path.join(ROOT, "ui", "playground.html"), "w", encoding="utf-8").write(out)
print("ui/playground.html written")
