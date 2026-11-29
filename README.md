Academic Website of Yunbei Zhang.

https://yunbeizhang.github.io/

## Analytics

`.github/workflows/analytics.yml` keeps two kinds of data in the private
repository `analysis-data`:

- Google Scholar, twice a day through SerpAPI (`scripts/update_scholar.py`,
  `SERPAPI_KEY` secret). It also updates `assets/scholar.json`, the number shown
  beside "Scholar" on the homepage.
- Google Analytics aggregates, once a day (`scripts/update_visitors.py`,
  `GA_PROPERTY_ID` and `GA_CREDENTIALS` secrets).

The workflow writes to `analysis-data` with the `DATA_TOKEN` secret.

To import a saved SerpAPI author response without making requests:

~~~sh
python3 scripts/update_scholar.py --from-json page1.json [page2.json ...] \
  --at 2026-11-27T18:00:00Z --output-dir /tmp/scholar-import --history /tmp/scholar-import/history.json
~~~
