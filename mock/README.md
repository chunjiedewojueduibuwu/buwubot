# Mock Fallback Configuration

This directory provides neutral placeholder configuration when `LOCAL_DATA_DIR` is not set.

- `site-config.json`: Default UI branding and application metadata used in standalone public / test / preview runs.
- When running locally with real private data, set `LOCAL_DATA_DIR` to the sibling `../buwubot-local` directory containing `site-config.json`, optional `.env`, and `data/`.
