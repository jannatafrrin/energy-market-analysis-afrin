# Project Log — NEM Carbon Intensity Analytics

This log tracks every meaningful decision made on this project, with
rationale. It's the raw material for the README's architecture section
and for explaining "why" in interviews.

## Decisions Log
| Day | Decision | Rationale |
|------|----------|-----------|
| Day1 | Use OpenNEM, not raw AEMO NEMWEB | Cleaner grain, industry-standard starting point |
| Day1 | Scope to NSW1 + SA1, 30-min interval, 12 months | Coal-heavy vs renewables-heavy contrast makes comparisons meaningful; 30-min granularity is sufficient for the analytical questions, avoids unnecessary data volume |

## [Day 2] Data access method: API over manual CSV export

**Decision:** Use OpenElectricity API (scripted pull) instead of the site's manual CSV export button.

**Context:** OpenNEM has rebranded to OpenElectricity. The old open/keyless API is 
deprecated. The site's chart export offers fixed range presets (1D/3D/7D/30D/1Y/ALL) 
and a separate 5m/30m interval toggle. It was unclear whether 30m resolution is 
preserved reliably at 1Y range, and this wasn't worth testing further.

**Rationale:**
- Project requires 30-min granularity across 12 months, 2 regions (NSW1, SA1). Manual export doesn't scale or reproduce cleanly at that volume.
- A scripted API pull (via data_pipeline.py) is reproducible, auditable, and re-runnable 
  — which manual browser downloads are not.
- Requires registering a free API key at platform.openelectricity.org.au.

**Trade-off accepted:** Slightly more setup time (API key registration, auth handling) 
in exchange for a durable pipeline design.

## [Day 3] API integration debugging: 5-min pull, region parsing

**Context:** First working end-to-end test pull from the OpenElectricity API 
(get_network_data), covering NSW1/SA1-adjacent groundwork before the full 
12-month build.

**Issues encountered and resolved, in order:**

1. **SSL certificate verification failure** — machine-level issue, not the API. 
   macOS Python.org install had a stale (2023) certificate bundle. Fixed via 
   `Install Certificates.command`.

2. **30-minute interval not supported by the live API** — despite matching 
   documented examples, the API only accepts 5m/1h/1d/7d/1M/3M/season/1y/fy. 
   Decision: pull at 5m resolution and aggregate to 30m in the pipeline, 
   preserving the original granularity requirement rather than dropping to 1h.

3. **Date parameter type mismatch** — the client library calls `.isoformat()` 
   internally, so it expects raw `datetime` objects, not pre-formatted strings.

4. **Unrelated library validation bug** on `get_facilities()` (a status value, 
   'commissioning', not recognised by the installed library version). Not 
   relevant to our actual data needs — `get_network_data()` is unaffected.

5. **Nested response structure** — `response.to_pandas()` silently dropped 
   region info. Root cause found by inspecting the raw response object directly: 
   structure is `response.data` (per metric) → `.results` (per region) → 
   `.data` (per timestamp) → `.root` (datetime, value). Solved by writing a 
   manual parsing loop instead of relying on the built-in conversion.

**Outcome:** Confirmed working pull of 5-min power data for all 5 NEM regions, 
correctly filterable to NSW1, with timezone-aware timestamps (+10:00 baked in).

**Principle reinforced:** when a library's behaviour doesn't match expectations, 
inspect the actual object/response directly (type, raw structure, pydantic's 
`model_fields`) rather than guessing at attribute names.

## Stage 1 completion — EMISSIONS metric, region filter, 1-week pull, resample

**Decision: Aggregate power via mean, emissions via sum when resampling 5-min  to 30-min**

- Checked `response.data[1].results[0].columns` on the emissions series and found `unit='t'` (tonnes) — a per-interval quantity, not an intensity (e.g. tCO2e/MWh).
- `power` is reported in MW — an instantaneous rate, so averaging six 5-min readings gives a correct 30-min average.
- `emissions` at unit 't' represents tonnes emitted *within* that 5-min window — a quantity, not a rate — so it must be **summed**, not averaged, across the six readings. Averaging would have understated total emissions by ~6x.
- Verified via `pd.pivot_table` (to split metric into separate columns) + `groupby("region").resample("30min").agg({"power": "mean", "emissions": "sum"})`, since a single aggregation rule can't be applied differently per column without pivoting first.

**Decision: Filter to NSW1/SA1 immediately after determining region, before appending to rows**

- The API's `get_network_data` doesn't support filtering by region in the request — it always returns all 5 NEM regions.
- Filtering in the parsing loop (via `if region not in (...): continue`) avoids building rows for the 3 unused regions, rather than fetching everything into a DataFrame and filtering afterward.

**Decision: Save NSW1 and SA1 as two separate raw CSVs, not one combined file**

- Keeps the raw layer consistent with "minimal changes from source" — treats each region as its own extract, matching how staging/warehouse design will likely load them.

**Result:** `data/raw/nsw1_sample_1week.csv`, `data/raw/sa1_sample_1week.csv` — 336 rows each (7 days × 48 half-hour intervals), power (MW, mean) and emissions (t, sum) for the week of 2026-08-10 to 2026-08-16.

**Stage 1: complete.**

## Stage 2: Staging Layer

**Decision: SQLite over CSV/pandas for staging.**
Chosen because this is explicitly a SQL portfolio project — staging in SQLite
lets SQL querying start immediately, rather than deferring it to a separate
"Stage 3" of the project.

**Decision: Combined stg_carbon_intensity table, not split stg_power/stg_emissions.**
Power and emissions were pulled from the same API call, at the same grain
(region + 30-min interval) — there's no genuine separate "raw power" feed to
stage independently. Carbon intensity (tCO2/MWh) is computed once here rather
than deferred to an analytics layer, because it's a fixed physical ratio
(emissions / (power * 0.5)) used identically by every downstream query in this
project, not a business judgment call that varies by use case. Computing it
centrally in staging reduces the risk of inconsistent recalculation across
future SQL queries.

**Table: stg_carbon_intensity**
| column | type | notes |
|---|---|---|
| interval | TEXT | ISO timestamp, +10:00 offset preserved |
| region | TEXT | NSW1 / SA1 |
| power_mw | REAL | 30-min average power |
| emissions_tco2 | REAL | 30-min summed emissions |
| carbon_intensity | REAL | emissions_tco2 / (power_mw * 0.5) |

**Verification:** Loaded 672 rows (336 per region). GROUP BY query confirmed
NSW1 avg carbon intensity ~0.55 tCO2/MWh vs SA1 ~0.12 tCO2/MWh — consistent
with NSW1's coal-heavy generation mix vs. SA1's high renewable penetration.

## Stage 2 continued: Adding fuel-type breakdown

**Motivation:** Two of Problem 1's core questions ("which fuel types drive
carbon intensity spikes") require fuel-type-level data, but the original
pipeline only grouped by region — power and emissions were already blended
across every generator before reaching us.

**Discovery process:**
- Checked `get_network_data`'s full signature via `inspect.signature()`
  (not `help()`, which got stuck in a pager mid-session) — found
  `secondary_grouping: Literal['fueltech', 'fueltech_group', 'status', 'renewable']`.
- Chose `fueltech_group` over `fueltech` — the group-level classification is
  the right grain for a "which fuel types" comparison; raw `fueltech` would
  likely be per-unit/per-technology detail, too granular for this analysis.
- `FueltechGroupType` turned out to be a Python `Enum`, not a `Literal` type —
  `typing.get_args()` returned nothing (`()`) because that only works on
  `typing` constructs. Iterating `for member in FueltechGroupType` was the
  correct way to list an enum's values. Useful distinction to remember:
  `DataMetric.POWER` (used since Stage 1) is also an enum member, not a
  string constant.
- Ran a small, cheap inspection call (1 day, POWER only, first 5 series names
  printed) before touching the real pipeline, to see the actual API response
  format rather than guessing it. This revealed series names like
  `power_NSW1|battery_charging` — a pipe-delimited format combining metric,
  region, and fueltech, not the simple underscore format from Stage 1.

**Parsing fix:** the original `series.name.split("_", 1)` logic broke two
ways once fueltech was added — it doesn't know about the `|` separator, and
`battery_charging` would incorrectly split on its own underscore. Fixed with
a two-step split: `|` first (metric+region vs. fueltech), then `_` for
metric vs. region.

**Decision: collapse battery_charging/battery_discharging into "battery".**
The raw API splits battery into charging and discharging as separate series.
Kept as one category in staging for simpler fuel-type comparisons; the full
charge/discharge detail is still available any time by removing one `if`
block in the pipeline (nothing is lost — this is a staging-time choice, not
an API limitation). Flagged as a good candidate for a future standalone
mini-analysis: whether SA1's battery discharges during its highest-carbon-
intensity hours, effectively displacing dirtier generation.

**Environment side-quest:** while testing this, discovered the pipeline's
API key was only ever set via a manual `export` in one now-closed terminal
session — never actually moved to a permanent `.env` file, despite that
being the original plan from Stage 1 setup. Fixed by creating `.env` +
`python-dotenv`, confirmed `.env` was already correctly git-ignored. The old
key was also pasted in a chat log during this debugging, so it was revoked
and regenerated as a precaution, then re-verified working.

**Result:** row count grew from 672 to 4,704 (336 intervals × 2 regions ×
9 fuel types: battery, bioenergy, coal, distillate, gas, hydro, pumps,
solar, wind). Sanity-checked NSW1's average power by fuel type — coal
dominates at ~5,442 MW average, more than 3x solar (~1,738 MW), consistent
with NSW's known coal-heavy generation mix. Distillate averaged 0 MW for
the week, which is expected (diesel peaking plants only fire during extreme
demand events), not a data error.

**Staging table update:** `stg_carbon_intensity` rebuilt with a `fueltech`
column added. Added a divide-by-zero guard (`.fillna(0)`) for fuel types
with 0 MW average power in a given interval (e.g. distillate), which would
otherwise produce `NaN`/`inf` carbon intensity values. Verified via a
diagnostic query (`scripts/check_carbon_intensity.py`) — no null or
implausible (>100 tCO2/MWh) values found across all 4,704 rows.


## Stage 3: SQL Analysis — Window Functions

**Workflow change:** built `scripts/run_query.py`, a reusable runner that
takes a `.sql` file path and prints results as a table via
`pd.read_sql_query()`. Chosen over ad hoc terminal one-liners specifically
because multi-line inline SQL in the terminal caused repeated paste/escaping
issues this session. Queries now live as permanent, documented
`.sql` files in `sql/`, each with a comment header stating the business
question it answers — doubling as portfolio artifacts, not just working code.

**Query 1: Top carbon-intensity fuel type per region (`top_fueltype_per_region.sql`)**
Introduced `RANK() OVER (PARTITION BY region ORDER BY AVG(carbon_intensity) DESC)`
wrapped in a subquery, filtering `WHERE rank = 1` in the outer query. Window
functions attach a calculated value to every row without collapsing them
(unlike `GROUP BY`, which does collapse rows) — necessary because `WHERE`
can't reference a window function's result at the same query level it was
calculated, since window functions execute after `WHERE`/`GROUP BY` in SQL's
logical processing order. Result: NSW1's top emitter is coal (0.89 tCO2/MWh),
SA1's is gas (0.48) — SA1 has no coal in its generation mix at all.

**Query 2: Least-dirty non-zero fuel type per region (`least_dirty_fueltype_per_region.sql`)**

- Fix: `HAVING avg_carbon_intensity > 0`, placed after `GROUP BY` inside the
  subquery. `HAVING` filters groups by an aggregate's result, after
  aggregation — the correct tool for this, versus `WHERE`'s row-level
  filtering before aggregation. Confirmed `HAVING` runs before `RANK()`
  calculates, so the zero-emission groups are correctly excluded from the
  ranking itself, not just hidden after the fact.

Result: NSW1's least-dirty non-zero source is bioenergy (0.033 tCO2/MWh) —
a genuinely distinct answer from its top emitter (coal). SA1's least-dirty
and top emitter are the *same* fuel type (gas, 0.484) — SA1's non-zero
generation mix is effectively binary: renewables (zero-emission) or gas,
nothing in between. Worth remembering as a real characteristic of SA1's
generation mix, not a query error.

## Stage 3 continued: Regional carbon intensity by hour of day

**The bug:** first attempt at "carbon intensity by hour" applied `AVG(carbon_intensity)`
directly across all rows in a hour bucket — but `stg_carbon_intensity` has one row
per fuel type per interval, so each hour bucket contains 9 rows (one per fuel type),
5-6 of which (wind, solar, hydro, battery) sit at exactly 0.0. A plain `AVG()`
treats every fuel type as equally weighted regardless of how much power it actually
contributed, so the result was dragged toward the many zero-emission rows
regardless of true generation volume. Symptom: every hour landed within
0.168-0.170 tCO2/MWh — suspiciously flat, and far below the known fuel-type
averages (coal alone averages 0.89). A pre-computed ratio column like
`carbon_intensity` is only valid at the grain it was calculated at (per fuel
type, per interval) — aggregating it further with a simple average across a
different grain (fuel type collapsed) produces a number that runs without
error but is not physically meaningful.

**The fix:** recompute the true region-level carbon intensity from first
principles, in two layers:
1. Inner subquery: `SUM(power_mw)` and `SUM(emissions_tco2)` across all fuel
   types, grouped by `region` and hour (extracted via `strftime('%H', interval)`)
   — collapsing 9 fuel-type rows into one true regional total per hour.
2. Outer query: `total_emissions / (total_power * 0.5)`, applied to the
   already-summed totals, with explicit parentheses (operator precedence
   otherwise evaluates left-to-right, giving a different and wrong number).
   This division has to happen in the outer query, not the inner one —
   `SUM()` must fully resolve as an aggregate before it can be divided;
   you can't reference an aggregate's result in the same `SELECT` list
   where it's still being calculated.

**Finding:** NSW1's carbon intensity is lowest overnight (~0.32-0.36,
hours 00-04) and rises sharply through the morning, peaking around hour 13
(~0.675) before falling back overnight. This is the opposite of a naive
expectation that midday solar would lower carbon intensity — instead, it
appears demand-driven dispatch (more coal/gas brought online to meet
afternoon peak demand) outweighs solar's downward effect on the intensity
ratio. Flagged as a lead to investigate directly against demand data next, ties into Problem 1's question of whether high demand
correlates with higher emissions.

## Stage 3 continued: Pulling demand data (`get_market` endpoint)

**Motivation:** Problem 1's third question — does high demand correlate with
higher emissions — needs actual demand figures, which generation data alone
can't answer. Investigated after noticing carbon intensity peaks midday
(Stage 3, hourly query), contrary to a naive "solar lowers midday intensity"
expectation.

**New endpoint, new conventions:**
- Demand lives on `get_market()` (taking `MarketMetric`), a structurally
  different method from `get_network_data()` (`DataMetric`) used for all
  prior pulls. Confirmed via `inspect.signature()` before writing any code.
- `get_market()` has no `secondary_grouping` parameter at all — makes sense,
  since demand has no fueltech dimension to break down by.
- `network_region` only accepts a single string, not a list — to get both
  NSW1 and SA1 in one call, used `primary_grouping="network_region"`
  (returns all 5 NEM regions) and filtered in the parsing loop, same pattern
  as Stage 1's original `get_network_data()` approach before
  `secondary_grouping` was added.
- Series naming is simpler than the fueltech case: `demand_NSW1`, no pipe
  character — confirmed via a small 1-day inspection pull before writing the
  real pipeline. Needed only one `.split("_", 1)`, not the two-step
  pipe-then-underscore split the fueltech pipeline required.

**Real API bug caught via docs, not the response object:** `series.columns`
returned `unit_code=None` for demand (unlike emissions, which populated
`unit='t')` — no way to confirm MW vs MWh from the response itself. Checked
docs.openelectricity.org.au directly instead, which confirmed `demand` is a
rate (MW), correctly comparable to `power_mw` — but also flagged a known bug:
the API's own 30-min aggregation for `demand` currently sums instead of
averaging. Worked around it by pulling at native 5-min resolution (same as
Stage 1) and resampling to 30-min with `mean` in pandas, rather than trusting
the API's own longer-interval aggregation for this metric.

**Design decision: separate pipeline and output, not merged into
`stg_carbon_intensity`.** Demand is (region, interval) grain — no fueltech —
while `stg_carbon_intensity` is (region, fueltech, interval). Merging demand
in would mean duplicating the same demand value across all 9 fueltech rows
per region/interval, misleadingly implying demand varies by fuel type. Built
`demand_pipeline.py` as a standalone script, saving to
`data/raw/{region}_demand_1week.csv` — deliberately different filenames from
the existing `{region}_sample_1week.csv` to avoid overwriting Stage 1/2 data.
A `stg_demand` table (or direct join at query time) is the planned next step,
kept separate from `stg_carbon_intensity` rather than merged.

**Result:** 672 rows (336 intervals x 2 regions), saved to
`nsw1_demand_1week.csv` / `sa1_demand_1week.csv`. Sanity-checked against
known generation magnitudes — NSW1 midnight demand (~8,164 MW) sits in the
same order of magnitude as total generation from the earlier hourly query.

## Stage 3 continued: Demand correlation

**New table:** built `stg_demand` (`scripts/load_demand_staging.py`) from
the raw demand CSVs — simpler than `load_staging.py` since there's no
derived ratio to calculate, just a column rename (`demand` → `demand_mw`)
for unit clarity, consistent with `power_mw`.

**JOIN:** combined a region/interval-grain carbon intensity
subquery (sum emissions and power across all 9 fuel types, then divide)
with `stg_demand`, matching on both `region` AND `interval` — a single-
column join would have paired NSW1's demand with SA1's intensity at
matching timestamps, which are unrelated. Required qualifying `region`/
`interval` with table aliases (`ci.region` vs `d.region`) since both
tables share those column names.

**Finding:** demand and carbon intensity visibly move together in NSW1's
evening peak (e.g. 14 Aug, 18:00-19:30: demand ~9,900-10,000 MW, intensity
consistently >0.64) and both drop together overnight. Midday is more
nuanced — NSW1's lowest demand and lowest intensity of the day often
coincide (~10am-2pm), consistent with solar reducing net grid draw and
emissions simultaneously. SA1 shows an even sharper pattern: intensity
drops near-zero (0.005-0.02) during most midday hours regardless of exact
demand level, then spikes in the evening as solar disappears and gas
picks up the load (e.g. 13 Aug, 17:00-18:30: intensity jumps 0.32→0.41
as demand rises). Confirms Problem 1's demand-correlation hypothesis
directionally; a formal correlation coefficient is a natural next step
rather than eyeballing the full 672-row result.

## Stage 3 continued: Pearson correlation coefficient (demand vs. carbon intensity)

**Manual calculation:** SQLite has no built-in `CORR()` function
(unlike Postgres). Computed Pearson's r from its underlying formula using
only `SUM()`, `COUNT()`:

r = (n·Σxy − Σx·Σy) / √[(n·Σx² − (Σx)²) · (n·Σy² − (Σy)²)]

**Three-layer structure**, each layer depending on the previous one's
fully-resolved output:
1. `joined` — the existing `demand_correlation.sql` logic (carbon intensity
   summed/divided per region+interval, joined to `stg_demand`), unchanged
2. `level1` — six aggregates computed per region from `joined`: `n`,
   `sum_x`, `sum_y`, `sum_xy`, `sum_x2`, `sum_y2`
3. Outer query — assembles the final `r` using only arithmetic on
   `level1`'s already-aggregated columns

**Debugging journey:** several attempts collapsed the three layers into a
single flat `SELECT` with no subquery nesting. 
Fixed by rebuilding bottom-up: confirm the innermost layer alone, then wrap
the next layer around it as a subquery in `FROM ( ... ) AS alias`, one
layer at a time, rather than trying to write all three layers at once.

**Finding:** NSW1 r = 0.43 (moderate positive correlation between demand
and carbon intensity), SA1 r = 0.28 (weaker). Consistent with earlier
observations — SA1's intensity is driven heavily by solar availability
(near-zero at midday regardless of demand level), which dilutes a pure
demand-vs-intensity relationship compared to NSW1's more directly
demand-driven, coal/gas-dependent dispatch. Closes Problem 1's fifth and
final core question with a calculated, not estimated, result.

## Stage 3 continued: Extending to 60-day range

**New API constraint discovered via docs:** the
5-minute interval cap is 8 days maximum per request (confirmed at
docs.openelectricity.org.au/api-reference/data-limits/), surfaced by a
`400 Bad Request` when attempting a direct 60-day pull at `interval="5m"`.
Solved by chunking: looping in 8-day windows, calling the API once per
chunk, and appending all chunks' parsed rows into one combined list before
resampling — rather than switching to a coarser native interval, which
would have meant losing precision in the final 30-min resample.

 NSW1's 60-day row count (40,320 total,
2,880 per fueltype × 9 fueltypes) initially looked short of the expected
51,840 (60 × 48 × 2 regions × 9 fueltypes). Investigated via
`value_counts()` rather than assuming a data gap — confirmed SA1 simply
has 5 fuel types, not 9 (no coal, bioenergy, hydro, or pumps), consistent
with the original 1-week finding, now confirmed as a structural fact
about SA1's generation mix rather than a 1-week coincidence.

**Real bug surfaced by more data:** the longer window exposed a case the
1-week sample never hit — `distillate` showing `inf` carbon intensity,
from non-zero emissions divided by 0 average power (a brief 5-min firing
event that rounds to ~0 once resampled to 30-min, but still contributes
real emissions). The original `.fillna(0)` guard only caught `NaN`
(0÷0), not `inf` (nonzero÷0) — a different special float value entirely.
Fixed with `.replace([np.inf, -np.inf], 0)` before the `NaN` fill.

**Result:** core findings hold up across 60 days — NSW1 coal carbon
intensity is stable (0.890 vs. 0.891 in the 1-week sample), confirming
the original finding wasn't a short-window fluke. `distillate` now shows
real nonzero values (0.017 NSW1, 0.054 SA1), a genuine behavior the
1-week window was too short to capture.

## Stage 3 continued: Re-verifying findings against 60-day data

Re-ran all six original analytical queries against the full 60-day dataset
(June 18 - August 17) to check whether 1-week findings held up with more
data and seasonal variation.

**Stable findings (unchanged in substance):**
- NSW1's top emitter remains coal (0.890 vs. 0.891 in the 1-week sample)
- SA1's top emitter remains gas (0.484, identical)
- NSW1's low-carbon windows remain hours 01:00-03:00
- NSW1's intensity still peaks midday/early afternoon (shifted from ~13:00
  to ~15:00, same general shape)

**Changed findings, with explanation:**
- NSW1's least-dirty non-zero fuel type changed from bioenergy (0.033) to
  distillate (0.017). Not a new bug — distillate averaged exactly 0.0 in
  the 1-week sample (no firing events occurred in that window), so it was
  excluded by the `HAVING avg_carbon_intensity > 0` filter. The 60-day
  data captures real, intermittent distillate firing events (the same
  ones that originally caused the `inf` bug), giving it a genuine non-zero
  average lower than bioenergy's.
- Demand-carbon intensity correlation shifted meaningfully: NSW1 from
  r=0.43 to r=0.33 (weaker), SA1 from r=0.28 to r=0.35 (stronger) — the
  two regions are now much closer together than the 1-week sample
  suggested. Interpreted as the 1-week sample being more vulnerable to
  that specific week's idiosyncrasies (weather, demand pattern); the
  60-day figure, spanning more real-world variation, is the more
  defensible estimate of the underlying relationship. The qualitative
  finding (demand and carbon intensity are weakly-to-moderately
  positively correlated in both regions) held; only the regional
  difference narrowed.

**Conclusion:** most core findings are robust across data volume, which
is itself a useful validation step. The correlation coefficient is a
standalone result (answers Problem 1's demand question directly) rather
than an input to further calculations — its most valuable next use is
visualization in the Stage 4 dashboard (e.g. a demand-vs-intensity
scatter plot per region).

## Stage 4: Dashboard (Tableau)

**Tool choice:** Power BI Desktop doesn't run natively on macOS (Windows-only,
requiring a VM) — confirmed via docs before installing anything. Switched to
Tableau Desktop, which has native Apple Silicon support, confirmed via
Activity Monitor (Kind: Apple) and About Tableau (2026.3.1, Mac with Apple
Silicon).

**ODBC attempted, then abandoned — a real, documented limitation, not a
config mistake:** built a full SQLite ODBC connection (unixODBC + sqliteodbc
via Homebrew, DSN registered in both `~/.odbc.ini` and iODBC's
`~/Library/ODBC/` location, since Tableau uses iODBC specifically, distinct
from the unixODBC files used elsewhere). Connection tested successfully via
`isql` at the command line — but Tableau Desktop itself couldn't load the
driver (empty Driver dropdown, "drivers not installed" error). Root cause:
Tableau's code-signing/library-validation requirements reject unsigned,
Homebrew-built `.so` drivers — a known class of issue affecting other
databases too (confirmed via Tableau's own KB for similar Postgres/Snowflake
cases on Mac). Pivoted to exporting query results as CSVs
(`scripts/export_dashboard_data.py`) and connecting Tableau to those
directly — appropriate here since the dataset is a fixed 60-day snapshot,
not continuously updating.

**Debugging: Tableau's "+" connections button vs. "New Data Source":**
repeatedly added new CSVs via the "+" icon inside an existing data source's
Connections panel, which relates/merges tables rather than creating an
independent source — caused field-name collisions and broken "Rem..."
references across multiple charts. Fixed by always using the top menu
Data -> New Data Source for each new CSV, never the in-panel "+".

**Debugging: aggregation collapsing scatter/line charts to single points:**
numeric fields (hour-of-day, demand) were auto-summed by Tableau's default
aggregation, collapsing thousands of rows into 1-2 marks. Fixed by
converting categorical numeric fields (e.g. hour 0-23) to Dimensions rather
than Measures, and/or adding the right field to Detail so each row stays a
distinct mark.

**Result:** 4-chart dashboard — demand vs. carbon intensity scatter (visual
confirmation of the r=0.33/0.35 correlation), NSW1 hourly pattern, fuel-type
comparison bar chart, lowest-carbon windows per region. Exported as a static
image for the repo rather than published live, given the ODBC/signing
constraint above.

---

## Correction: scope note (12-month plan superseded)

The original Decisions Log entry (2026-07-27) scoped this project to 12
months of data. That plan was superseded during Stage 3 — see "Extending
to 60-day range" below, which explains the 8-day API chunking constraint
that shaped the actual approach. Final scope: 60 days (2026-06-18 to
2026-08-17). A full 12-month pull remains a documented future extension,
not the delivered scope.

## Project completion

All five of Problem 1's core questions answered and validated against the
full 60-day dataset (see README.md for the consolidated findings). Stage 4
dashboard built in Tableau, exported as a static image given the
ODBC/code-signing constraint documented above. Repository made public at
github.com/jannatafrrin/energy-market-analysis-afrin, after confirming no
committed secrets (API key history checked; `.env` confirmed never
committed). README updated to reflect 60-day figures throughout, replacing
the earlier 1-week numbers left over from Stage 1-2 drafts.