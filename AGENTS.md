# Local dashboard

Leave user-started Sports Analytics dashboard processes running. Verify changes with the Flask test client or an isolated server using a separate loopback port. Restart or replace a user-started dashboard only when the user explicitly requests a restart.

# Model documentation

Keep the strategy brief and implementation notes current for each affected sport when updating a model. Edit `models/STRATEGY_BRIEFS.md` and the applicable method README or sport-specific source. Add new method and sport combinations to `scripts/publish_model_docs.py` and provide both guides. Verify the PDF build with `.venv/Scripts/python.exe scripts/publish_model_docs.py`. The `SportsAnalyticsStrategyDocsSync` Windows task mirrors updates to Google Drive under `Sports Analytics / Strategies / Player Stats or Game Outcome / Method / Sport`.
