# Ingestion (pbk-ingest)

This page covers the ingestion layer, whose code lives in [pbk-ingest](https://github.com/Redcart/pbk-ingest/tree/dev). It runs in two steps:

- **Extract:** a **Cloud Run Job** collects the station list and every station page, parses them and merges them into one snapshot. It writes the raw responses and the snapshot to **Google Cloud Storage (GCS)**, then publishes a **Pub/Sub** message.
- **Load:** a **Cloud Run Function** validates the snapshot and appends it to **BigQuery** (bronze layer).

| | |
|---|---|
| 🧱 **Stack** | Python 3.14, `uv`, `httpx`, Pydantic v2, BeautifulSoup |
| 📏 **Size** | about **600 lines** of source, **97% test coverage** of the source, run in **under a second** with no network |
| ⚡ **Speed** | a full run (**1 master call + ~1,700 station pages**) takes about **20 s** |
| 💰 **Cost** | about **$8–12 a month** in production (estimate, one environment at a 5-minute frequency). The write cost was cut by **99%** by writing two objects per run instead of one per station |

## 🗺️ Under the hood

**Every 5 minutes** the platform takes a complete picture of the PubliBike network: about **1,700 stations** and **8,000 bikes**. The API only returns the **current** state, so a missed snapshot is lost for good. The ingestion is built around that fact: it must be fast, reliable, cheap, idempotent, and it must never overwrite what it has already stored.

```mermaid
graph LR
    S["Cloud Scheduler<br/>every 5 min"] --> J["Cloud Run Job<br/>extract"]
    A["PubliBike API<br/>1 master + ~1,700 pages"] --> J
    J -->|1. raw.jsonl| G["GCS"]
    J -->|2. data.json| G
    J -->|3. gs:// URI| P["Pub/Sub"]
    P --> F["Cloud Run Function<br/>load"]
    G --> F
    F -->|append, idempotent| B["BigQuery<br/>bronze"]
```

## 📌 At a glance

!!! abstract "Where this fits"
    - **Medallion architecture: this repository owns the bronze layer.** It lands the raw API responses (landing) and the parsed, validated snapshot (bronze) and stops there. Silver and gold are [built downstream by dbt](data-modelling.md).
    - **Event-driven.** Extract and load never call each other: a Pub/Sub message carrying the `gs://` URI of the snapshot connects them.
    - **Asynchronous collection with classified retries.** About **1,700 station calls** run concurrently (`httpx` + `asyncio`), and only transient errors are retried.
    - **Idempotent loading.** Pub/Sub delivers at least once, so the BigQuery job id is derived from the snapshot and a redelivered message can neither duplicate nor lose a row.
    - **Cost-aware storage.** **One file per run** instead of one per station, which cuts the write cost by **99%**.

## 🔄 One run, step by step

A run has two independent halves, joined only by a Pub/Sub message: **extract** collects and stores a snapshot, **load** moves it into BigQuery.

### 📥 1. Extract (Cloud Run Job)

```mermaid
sequenceDiagram
    autonumber
    participant S as Cloud Scheduler
    participant E as Extract (Cloud Run Job)
    participant API as PubliBike API
    participant G as GCS
    participant P as Pub/Sub

    S->>E: start the job (every 5 min)
    E->>API: GET master (5 attempts)
    API-->>E: ~1,700 stations
    par every station, capped by a semaphore
        E->>API: GET station page (3 attempts)
        API-->>E: JSON wrapping HTML
        E->>E: parse and merge with the master
    end
    E->>G: write raw.jsonl
    E->>G: write data.json
    E->>P: publish the gs:// URI of data.json
```

The calls, in order:

1. **Start**
    - Read the settings and set `now` to the run start, truncated to the minute (it becomes `observed_at` and `snapshot_id`).
2. **Collect** (`get_all_stations_data`)
    - **Master call:** list of about **1,700 stations**, retried up to **5 times**.
    - **Station calls**, all stations at once: fetch the page (up to **3 attempts**), parse it (**never retried**: a missing table fails the run) and merge it with the master data.
    - Build the snapshot (`data.json`) and the raw pages (`raw.jsonl`).
3. **Write to GCS** (`write_to_gcs`)
    - Write **`raw.jsonl` first**, **`data.json` last**, and return the `gs://` URI of `data.json`.
4. **Publish**
    - Send the URI to Pub/Sub and wait for the acknowledgement.

!!! warning "Failure rule"
    Any failure that survives its retries stops the run before step 3. **Nothing is written or published**, and the next 5-minute tick takes over.

### 🗄️ 2. Load (Cloud Run Function)

```mermaid
sequenceDiagram
    autonumber
    participant P as Pub/Sub
    participant L as Load (Cloud Run Function)
    participant G as GCS
    participant B as BigQuery bronze

    P->>L: deliver the message (at least once)
    L->>G: read data.json
    L->>L: validate the snapshot
    L->>B: load job, id derived from the snapshot
    alt job id already exists
        L->>B: look at the existing job
        Note over L,B: succeeded: skip. failed: retry with a new suffix, up to 3 attempts
    end
```

The calls, in order:

1. **Receive**
    - Pub/Sub triggers the function with a message.
    - Decode it: the body is the `gs://` URI of `data.json`.
2. **Read**
    - Read the settings.
    - Download `data.json` from GCS.
3. **Validate**
    - Check the snapshot structure. An invalid file raises and nothing is loaded.
4. **Load into BigQuery**
    - Append one row (ids, times, the whole snapshot as a JSON object) with a load job whose id is **derived from the snapshot**.
    - If that job id already exists: **succeeded** means already loaded, skip; **failed** means retry with a new suffix (`_r1`, `_r2`).
    - After **3 failed jobs**, raise an error.

!!! warning "Failure rule"
    An exception anywhere in this chain makes Pub/Sub **redeliver** the message. That is safe because the job id is **idempotent**.

## 🔍 Data examples: one station, end to end

The same station (a restaurant in Montreux) followed through every stage. The API responses are live captures of the public PubliBike API, shortened for readability; `…` marks cut content.

### 1. Raw: master endpoint

**Endpoint** (public, no authentication):

```
GET https://rest.publibike.ch/v1/public/all/stations
```

One call returns every station (about **1,700**). Identifiers are opaque encrypted strings, and the counters are cached, so they can differ by one from the station page.

```json
{
  "publibike": { "stations": [] },
  "velospot": {
    "responseData": [
      {
        "station_name": "1820 Restaurant & Cocktails Bar - Montreux",
        "station_address": "Grand' Rue 57, 1820 Montreux, Suisse",
        "station_id": "SElvRkxl…",
        "stationNumber": "600654",
        "lat": "46.434918464696615",
        "lng": "6.909835004160314",
        "detailsRoute": "https://www.velospot.info/customer/public/getStationInfo/…/SElvRkxl…",
        "totalBike": 3,
        "totalElectricalBike": 2,
        "totalNonElectricalBike": 1
      }
    ],
    "responseStatus": { "STATUS": "SUCCESS" }
  }
}
```

### 2. Raw: station page

**Endpoint**: one call per station, on the `detailsRoute` given by the master. It is never built from a template, because both ids are opaque encrypted strings.

```
GET https://www.velospot.info/customer/public/getStationInfo/<network_id>/<station_id>
```

The answer is **JSON wrapping an HTML fragment**: the bike list is only available as a table. This is what `raw.jsonl` keeps, untouched.

```json
{"renderHtml": "<div class=\"map-details-info-inner\"> … <h3 class=\"map-station-heading\">1820 Restaurant &amp; Cocktails Bar - Montreux</h3> … <tbody> <tr><td class=\"name\">000918e</td><td class=\"count\">41-45 km</td></tr> <tr><td class=\"name\">002110e</td><td class=\"count\">46-50 km</td></tr> <tr><td class=\"name\">002281m</td><td class=\"count\">&nbsp;</td></tr> </tbody> …"}
```

Rendered as the table it carries:

| Bike ID | Range |
|---|---|
| 000918e | 41-45 km |
| 002110e | 46-50 km |
| 002281m | (empty: not an e-bike) |

### 3. Bronze file: `data.json`

The parser turns the HTML into typed fields and merges them with the master. One station of the snapshot:

```json
{
  "snapshot_id": "20261207T144900Z",
  "observed_at": "2026-12-07T14:49:00Z",
  "source": "publibike",
  "stations": [
    {
      "station_id": "SElvRkxl…",
      "station_name": "1820 Restaurant & Cocktails Bar - Montreux",
      "station_address": "Grand' Rue 57, 1820 Montreux, Suisse",
      "lat": 46.434918464696615,
      "lng": 6.909835004160314,
      "station_number": "600654",
      "status": {
        "bikes": [
          { "bike_id": "000918e", "range": "41-45 km" },
          { "bike_id": "002110e", "range": "46-50 km" },
          { "bike_id": "002281m", "range": null }
        ],
        "total_bikes": 3,
        "total_electrical_bikes": 2,
        "total_non_electrical_bikes": 1
      }
    }
  ]
}
```

A bike with a range is an e-bike: the totals are computed from the parsed list, not copied from the master.

### 4. Bronze table: `bronze.publibike_snapshots`

One row per snapshot, every 5 minutes. The whole snapshot is stored as a JSON object in `payload`, untouched and not flattened.

| snapshot_id | observed_at | source | ingested_at | payload |
|---|---|---|---|---|
| 20261210T115000Z | 2026-12-10 11:50:00 | publibike | 2026-12-10 11:50:24 | `{"observed_at":"2026-12-10T11:50:00Z","snapshot_id":"20261210T115000Z","source":"publibike","stations":[ … 1684 stations … ]}` |
| 20261210T114500Z | 2026-12-10 11:45:00 | publibike | 2026-12-10 11:45:25 | `{ … 1684 stations … }` |
| 20261210T114000Z | 2026-12-10 11:40:00 | publibike | 2026-12-10 11:40:26 | `{ … 1684 stations … }` |

- `observed_at` is when the snapshot was taken, `ingested_at` when it landed in BigQuery: about 25 seconds later.
- The table is partitioned by day on `observed_at`, and nothing expires.

Any field can be read back from the payload, which is what the silver layer does. For example, the same station over time:

```sql
SELECT
  snapshot_id,
  observed_at,
  JSON_VALUE(s, '$.station_name') AS station_name,
  LAX_INT64(JSON_QUERY(s, '$.status.total_bikes')) AS total_bikes,
  LAX_INT64(JSON_QUERY(s, '$.status.total_electrical_bikes')) AS electrical
FROM bronze.publibike_snapshots,
  UNNEST(JSON_QUERY_ARRAY(payload, '$.stations')) AS s
WHERE observed_at > TIMESTAMP_SUB(CURRENT_TIMESTAMP(), INTERVAL 30 MINUTE)
  AND JSON_VALUE(s, '$.station_number') = '600654'
ORDER BY observed_at DESC
```

| snapshot_id | observed_at | station_name | total_bikes | electrical |
|---|---|---|---|---|
| 20261210T115000Z | 2026-12-10 11:50:00 | 1820 Restaurant & Cocktails Bar - Montreux | 3 | 2 |
| 20261210T114500Z | 2026-12-10 11:45:00 | 1820 Restaurant & Cocktails Bar - Montreux | 3 | 2 |
| 20261210T114000Z | 2026-12-10 11:40:00 | 1820 Restaurant & Cocktails Bar - Montreux | 3 | 2 |
| 20261210T113500Z | 2026-12-10 11:35:00 | 1820 Restaurant & Cocktails Bar - Montreux | 3 | 2 |

## 🧩 Design choices

### 1. Asynchronous collection with smart retries (`httpx`, not `requests`)

`requests` is synchronous: **1,700 calls** one after the other would take far longer than the **5-minute window**. Here a shared `httpx.AsyncClient` fires the station calls concurrently with `asyncio.gather`, behind a semaphore that caps the requests in flight so the API is never hammered.

With that many calls, one flaky response must not kill the run, and a retry must not hide a real bug. The retries are **classified**:

| Call | Attempts | Retried | Never retried |
|---|---|---|---|
| Station page | **3**, short backoff | transport errors, 5xx | 4xx, parser errors |
| Master | **5**, longer backoff | the same, plus an HTTP 200 whose body is empty or not JSON | 4xx |

- The master gets more attempts because it is a **single point of failure**: no master, no snapshot.
- A server that closes an open connection is not covered by the transport-level retries of `httpx`, so a small `with_retries` wrapper handles both kinds of failure and logs every failed attempt.
- Retries stay inside the same minute window, so the snapshot time is unaffected.
- The job runs with **`--max-retries 0`**: if it fails, the next 5-minute tick takes over instead of two runs overlapping.
- The parser **fails loudly**: an empty table means "no bikes docked", a missing table means "the site layout changed" and raises. A failing parse fails the run before anything is published, so a half-parsed snapshot never reaches BigQuery.

### 2. Medallion architecture: the bronze layer lives here, immutable

| Layer | Where | Content |
|---|---|---|
| **Landing** | GCS `raw.jsonl` | every API response, untouched |
| **Bronze** | GCS `data.json` and BigQuery `bronze` | parsed and validated snapshot, nothing flattened or typed |
| **Silver** | dbt | flattened, typed, deduplicated, Data Vault 2.0 |
| **Gold** | dbt | dimensions and facts |

This repository stops at **bronze**: landing and bronze are append-only, and silver and gold (built by dbt) can be rebuilt from them at any time. The raw responses are kept because `data.json` is already an interpretation: if the parser has a bug or ignores a field, the full history can be re-parsed, and the API will never return that past again.

### 3. Least privilege with service accounts

| Identity | Can do | Cannot do |
|---|---|---|
| **extract** (job and scheduler) | create objects in the bucket, publish to one topic, start its own job | read the bucket, touch BigQuery |
| **load** (function) | read the bucket, write to the `bronze` dataset, run load jobs | publish, delete, write files |
| **CI/CD** (one per repository and environment) | deploy this repository's job, function and scheduler | act for any other repository |

Only the load identity can write to BigQuery bronze. The extract side can only add files and publish: even a compromised extract job cannot rewrite history. Roles are granted on the resource (this bucket, this topic, this dataset), not on the project.

### 4. Idempotent loading into BigQuery

Pub/Sub delivers at least once, so the same snapshot can arrive twice. The load must neither duplicate it nor lose it.

- The BigQuery **load job ID is derived from the snapshot ID**, so a redelivered message hits the same job ID.
- If a job with that ID already exists, the code **looks at its state**: succeeded means already loaded and skipped; failed means retried under a new suffix, up to three attempts. Treating any conflict as "already loaded" would silently drop a snapshot whose first job failed.
- One load job per message, not streaming inserts, with an explicit schema and a table owned by Terraform.
- The payload is stored as a JSON **object**, so dbt can query it directly.
- Because the load is idempotent, the function can safely run with platform retries enabled.

### 5. Event-driven architecture

```
Scheduler  ->  Job (extract)  ->  GCS  ->  Pub/Sub  ->  Function (load)  ->  BigQuery
```

- **Decoupled.** Extract does not know BigQuery exists, and load does not know the API exists. Each has its own settings, identity and failure mode.
- **Claim-check message.** Pub/Sub carries only the `gs://` URI of the snapshot, not the **1 MB** payload.
- **Buffered and retryable.** A slow or failing load never blocks the next extract, and a failed message is redelivered.
- **Ordered writes.** **`raw.jsonl` first, `data.json` second, the message last**: a message never points to a file without its raw data behind it.
- **Recoverable.** If the function is down, snapshots pile up in GCS and can be loaded later by hand.

The choice of **one file per run**, rather than one per station, cuts the write cost by **99%**: about 486,000 object writes a day become 576.

## 🛠️ Supporting practices

- **Delivery:** CI/CD, environments and testing follow the platform-wide best practices; only the deploy steps (job, function, scheduler as three independent jobs) are specific to this pipeline.
- **Configuration:** one flat Pydantic settings class per entry point, read from environment variables, so each fails fast on exactly what it uses. No secrets in images or Git.
- **Pure parser:** text in, typed model out, no I/O, tested against saved real responses including the edge cases (mixed, e-bikes only, empty, secured parking).
- **Dependency injection:** the HTTP transport and the cloud clients are injected, which is what makes the tests offline.
- **Infrastructure split:** Terraform owns the static resources (accounts, bucket, topic, dataset); GitHub Actions owns the serverless ones, tied to the application's lifecycle.
