# Agriculture Climate Hazard Decision Engine v1.0

Deterministic decision engine for 23 agriculture and farm-system components. It follows the same scoring shape as the construction engine and uses the verified agriculture catalogue plus the v1 methodology.

Groundwater is not scored as a hazard. Crop heat thresholds are not copied from wheat, maize, rice, tomato, potato, chickpea, lentil, or cotton onto a different species.

## Score

For component `c`, hazard `h`, and phase `p` when a phase is selected:

`R = S[c,h,p] x H[h] / 100`

Compound score, when every participating hazard severity is at least 25:

`C = min(100, max(R) + lambda x mean(secondary R))`

`lambda` is 0.25 (moderate), 0.50 (strong), or 0.75 (critical). Drought and dry-soil depletion are combined once inside a water-stress compound. Dairy and housing heat-plus-humidity uses THI instead of adding the pair again.

`B = sum(S[h] x H[h]) / sum(S[h])` over the 11 catalogue hazards.

`Composite = 0.70 x Controlling + 0.30 x B`

`Controlling` is the highest single risk or triggered compound. A direct rule can raise the band. A critical rule sets the result to 100.

Bands:

- 0-19 NORMAL
- 20-39 MONITOR
- 40-59 CAUTION / PREPARE
- 60-79 MITIGATE / RESTRICT
- 80-100 CRITICAL / EMERGENCY

Phase susceptibility comes from the catalogue. The group score is used only when the phase is unknown. A different species in the same group keeps the reference phase scores and is marked `reference_screen`, but it does not inherit the reference crop's temperature threshold.

## Components

Crop production: cool-season cereals, warm-season cereals, rice and sugarcane, vegetables, pulses and oilseeds, cotton and tobacco, fruit.

Water and land: irrigation, water sources, drainage, soil.

Animals: livestock, poultry, housing and feed.

Infrastructure: buildings, machinery, roads, electricity.

Storage and protected cropping: seed and inputs, grain, cold storage, post-harvest processing, greenhouses.

Rice and sugarcane have separate phase profiles, as do cotton and tobacco. Normal rice ponding is not scored as flooding. Mark uncontrolled submergence when the water is above the crop.

## Run

Python 3.10 or newer.

```bash
pip install -r requirements.txt
copy .env.example .env
# edit .env — add Open-Meteo and Earth Engine credentials (see below)
python tests/test_engine.py
python tests/test_irrigation.py
python dashboard_server.py
```

The hazard dashboard is at `http://127.0.0.1:8766`. Choose the component, crop, and phase, then click **Fetch weather** or **Evaluate**. Fetch fills Open-Meteo weather immediately; SPI/SPEI then load from Earth Engine (background locally, synchronous on Vercel) and the page refreshes the drought fields when ready. Flood depth, waterlogging, and the supply ratio stay as farm entries. Missing hazard inputs are marked unavailable and are not treated as safe.

The dashboard lists the crop, water, soil, storage, and greenhouse groups. Livestock and farm-infrastructure components remain available through the API.

A separate irrigation water-balance tool is at `http://127.0.0.1:8766/irrigation`. It fetches a 14-day rain, FAO ET0, solar, UV and soil-moisture forecast, then estimates unmet demand as ETc − effective rainfall, checks the RAW irrigation trigger, and when irrigation is recommended refills to field capacity (FAO-56). Solar is shown for context (FAO ET0 already includes solar radiation); UV is context only and is not in the unmet-demand math. Forecast soil moisture is discounted and labelled; it is not treated as a field measurement. Crop coefficients follow `irrigation_crops.yaml`.

## Credentials (`.env` only — never in source)

Copy `.env.example` to `.env` and fill these keys. The app loads `.env` automatically.

| Variable | Purpose |
|---|---|
| `OPEN_METEO_API_KEY` | Open-Meteo API key (optional for light public use; required for commercial volume) |
| `GEE_SERVICE_ACCOUNT_FILE` | Path to your Earth Engine service-account JSON file (recommended) |
| `GEE_SERVICE_ACCOUNT_JSON` | Full service-account JSON text (alternative to the file) |
| `GEE_SYNC_DROUGHT` | Set `1` to force synchronous SPI/SPEI inside `/api/fetch` (Vercel does this automatically) |

Place the Earth Engine JSON next to the project (for example `gee-service-account.json`) and point `GEE_SERVICE_ACCOUNT_FILE` at it. Do not put real keys in the zip, git, or source files. An optional legacy `fetch_config.json` still works as a fallback, but `.env` is preferred.

`vercel.json` bundles `rules.yaml`, `component_overrides.yaml`, `catalogue_susceptibility.json`, `irrigation_crops.yaml`, `solar_uv_rule_supplement.yaml`, and `dashboard/**`. Set the same variables as host environment secrets on Vercel.

Regenerate the rule files after a methodology change:

```bash
python library_builder.py
```

That reads `agridecision/Agriculture_Climate_Hazard_Susceptibility_Catalogue_Verified_v2.docx` and rewrites `catalogue_susceptibility.json` and `rules.yaml`.

Solar/UV context rules load from `solar_uv_rule_supplement.yaml` (WHO UV worker screens, apple sunburn, tomato sunscald, greenhouse light/heat, livestock shade). Existing rule ids in `rules.yaml` are not replaced.

## Forecast use

The physical score is not reduced for lead time. Each row is labelled:

- `OPERATIONAL_0_72H`
- `PLANNING_DAY_4_7`
- `OUTLOOK_DAY_8_15`
- `SEASONAL_OUTLOOK` after 15 days

## Limits to replace

Verified design wind, drainage capacity, machine visibility, commodity moisture, cultivar chill, and greenhouse or livestock setpoints belong in the dashboard fields or a site-specific `component_overrides.yaml`. The packaged catalogue does not invent site design wind or drainage capacity. Lodging hard stops apply only to an explicit crop in a standing phase. WHO UV worker advice is shown separately and does not raise the crop score.
