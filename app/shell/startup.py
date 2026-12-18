"""Reduce round trips before Dash can mount the first workspace."""
from hashlib import sha256
from html import escape
from pathlib import Path
import re

from dash import Dash, dcc, html
from flask import Response, abort, request


_FIRST_DATA = Path(__file__).with_name('first_data.js').read_text(encoding='utf-8-sig')


_STARTUP = """
<div class="app-shell startup" role="status" aria-live="polite">
  <header><div class="brand-mark" aria-hidden="true">RX</div>
    <span class="brand-name">Sports Analytics</span></header>
  <main><div class="startup-status"><span class="action-spinner" aria-hidden="true"></span>
    Loading workspace…</div>
    <div class="startup-preview" aria-hidden="true"><div></div><div></div><div></div></div>
  </main>
</div>"""


class RouteHash(dcc.Location):
    """A read-only hash. No dashboard callback writes browser history."""
    _namespace = 'sports_workspace'
    _type = 'RouteHash'
    _children_props = []


class FirstVisit(html.Div):
    """Keep all Dash paths registered but mount each workspace on first use."""
    _namespace = 'sports_workspace'
    _type = 'FirstVisit'
    _children_props = []


class HistoryGraph(dcc.Graph):
    """Wait for a real historical selection before importing Plotly."""
    _namespace = 'sports_workspace'
    _type = 'HistoryGraph'
    _children_props = []


class GameGrid(html.Div):
    """Keep the game list in layout order and mount distant rows on approach."""
    _namespace = 'sports_workspace'
    _type = 'GameGrid'
    _children_props = []


def defer_workspaces(layout):
    for parent in ('sport-pages', 'page-content'):
        node = layout[parent]
        node.children = [
            FirstVisit(child, id='visit-' + child.id)
            if getattr(child, 'id', '').endswith('-page') else child
            for child in node.children
        ]
    return layout


class Dashboard(Dash):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._bundles = {}
        self._asset_groups = {}
        self.server.add_url_rule(
            self.config.routes_pathname_prefix + "_dashboard/<name>",
            "dashboard_asset", self._serve_bundle)

    def _serve_bundle(self, name):
        if name not in self._bundles:
            abort(404)
        data, mimetype = self._bundles[name]
        response = Response(data, mimetype=mimetype)
        response.set_etag(name)
        response.cache_control.public = True
        response.cache_control.max_age = 31536000
        response.cache_control.immutable = True
        return response.make_conditional(request)

    def _group(self, tags, kind, template, mimetype):
        # Only combine contiguous, plain tags generated for our own app assets.
        # Leave Dash dependencies, module scripts and development reloads alone.
        prefix = self.get_asset_url(kind + "/")
        pattern = re.escape(template).replace("URL", re.escape(prefix) + r'([\w-]+\.' + kind + r')\?m=[\d.]+')
        lines = tags.splitlines()
        files = [(i, match[1]) for i, line in enumerate(lines) if (match := re.fullmatch(pattern, line))]
        if len(files) < 2 or files[-1][0] - files[0][0] + 1 != len(files):
            return tags
        first, last = files[0][0], files[-1][0]
        source = tuple(lines[first:last+1])
        cached = self._asset_groups.get(kind)
        if not cached or cached[0] != source:
            folder = Path(self.config.assets_folder) / kind
            separator = b"\n;\n" if kind == "js" else b"\n"
            data = separator.join((folder / filename).read_bytes() for _, filename in files)
            name = sha256(data).hexdigest() + "." + kind
            self._bundles[name] = data, mimetype
            self._asset_groups[kind] = source, name
        else:
            name = cached[1]
        url = self.config.requests_pathname_prefix + "_dashboard/" + name
        lines[first:last+1] = [template.replace("URL", escape(url, quote=True))]
        return "\n".join(lines)

    def interpolate_index(self, **kwargs):
        if not self.server.debug and not self._dev_tools.hot_reload:
            kwargs["css"] = self._group(kwargs["css"], "css", '<link rel="stylesheet" href="URL">', "text/css")
            kwargs["scripts"] = self._group(kwargs["scripts"], "js", '<script src="URL"></script>', "text/javascript")
        # Both endpoints are fetched on every launch, once the renderer boots.
        prefix = escape(self.config.requests_pathname_prefix, quote=True)
        preload = "".join(f'<link rel="preload" href="{prefix}_dash-{path}" as="fetch" crossorigin="anonymous">'
                          for path in ("layout", "dependencies"))
        # Start the local read before the stylesheet and Dash scripts block
        # the parser. A slow read never delays the renderer.
        kwargs["css"] = (f'<script data-first="{prefix}_dashboard/first">{_FIRST_DATA}</script>'
                         + preload + kwargs["css"])
        # Keep the same status through both Dash's static and React loading
        # phases. It disappears as soon as the real layout replaces the loader.
        kwargs["app_entry"] += _STARTUP
        return super().interpolate_index(**kwargs)
