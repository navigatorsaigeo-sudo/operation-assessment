# Sharing this project

## What the recipient must do

1. Unzip the package.
2. `pip install -r requirements.txt`
3. Copy `.env.example` to `.env`.
4. Add credentials in `.env` only:
   - `OPEN_METEO_API_KEY=...` (if they have one)
   - `GEE_SERVICE_ACCOUNT_FILE=gee-service-account.json`
5. Place their own Earth Engine service-account JSON beside the project (name it as in `.env`).
6. Run:

```bash
python tests/test_engine.py
python dashboard_server.py
```

Open `http://127.0.0.1:8766`.

## What is intentionally not in the zip

- `.env` (real secrets)
- Earth Engine service-account JSON
- `fetch_config.json` with local paths
- `__pycache__`, `outputs`, caches

Weather still works without keys via the public Open-Meteo host. SPI/SPEI need Earth Engine credentials in `.env`.
