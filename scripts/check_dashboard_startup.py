"""Offline startup checks for the production HTML and Dash callback graph."""
from pathlib import Path
import re
import sys
from unittest import TestCase, main

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.dashboard import create_app
from check_dashboard_efficiency import post


class StartupChecks(TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = create_app()
        cls.client = cls.app.server.test_client()

    def test_assets_match_dash_order_and_revalidate(self):
        page = self.client.get('/').get_data(as_text=True)
        again = self.client.get('/').get_data(as_text=True)
        bundle = page.index('<script src="/_dashboard/')
        self.assertLess(page.index('react-dom@'), bundle)
        self.assertLess(bundle, page.index('dash_renderer.'))
        for kind, separator in [('css', b'\n'), ('js', b'\n;\n')]:
            paths = re.findall(r'"(/_dashboard/[0-9a-f]+\.'+kind+r')"', page)
            self.assertEqual(len(paths), 1)
            self.assertIn(paths[0], again)
            response = self.client.get(paths[0])
            self.assertTrue(response.cache_control.immutable)
            with self.subTest(kind=kind):
                assets = sorted((ROOT/'app/assets'/kind).glob('*.'+kind),key=lambda path:path.name)
                self.assertEqual(response.data, separator.join(asset.read_bytes() for asset in assets))
                self.assertEqual(self.client.get(paths[0], headers={'If-None-Match':response.headers['ETag']}).status_code, 304)
        self.assertEqual(self.client.get('/_dashboard/unknown.js').status_code, 404)

    def test_early_layout_and_status(self):
        page = self.client.get('/').get_data(as_text=True)
        for endpoint in ('/_dash-layout','/_dash-dependencies'):
            self.assertIn(f'rel="preload" href="{endpoint}" as="fetch" crossorigin="anonymous"',page)
            self.assertTrue(self.client.get(endpoint).is_json)
        self.assertIn('class="app-shell startup" role="status"', page)
        self.assertIn('historical-results history-view-pending',self.client.get('/_dash-layout').get_data(as_text=True))

    def test_team_does_not_render_hidden_career(self):
        values = {'workspace-page':'historical','sport':'NBA','market-url':'#historical-team',
                  'dataset':dict(sport='NBA',kind='team'), 'career-poll':0,
                  'career-job':dict(pending=True)}
        reply = post(self.app,'analyze_career',values,'dataset.data')
        self.assertNotIn('career-trend',reply.get('response',{}))
        self.assertIsNone(reply['sideUpdate']['career-job']['data'])


if __name__ == '__main__':
    main()
