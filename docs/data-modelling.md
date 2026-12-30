# Transformation (pbk-dbt)

This page covers the transformation layer, whose code lives in [pbk-dbt](https://github.com/Redcart/pbk-dbt/tree/dev). It turns the raw snapshots into a model of **stations** and **bikes** with **dbt** on **BigQuery**, in two layers:

- **Silver:** staging views type the JSON, then a **Data Vault 2.0** records **every change** of the network, with full history.
- **Gold:** a **Kimball star schema** of **dimensions** and **facts**, ready to query.

| | |
|---|---|
| 🧱 **Stack** | dbt Core, BigQuery, Python 3.14, Cloud Run Job, Cloud Scheduler |
| 📏 **Data** | **10 weeks** of snapshots: **1,699** stations, **9,956** bikes, **747,000** reconstructed trips |
| 🗜️ **History** | **29 million** station readings reduce to **1,891** rows of station history |
| ⚡ **Refresh** | every **15 minutes**, incremental |

## 🗺️ Under the hood

The source only ever describes the **current** network: every **5 minutes**, which stations exist and which bikes are listed at each. It **never says** that a station closed, that a bike left, or that a trip happened. The transformation is built around that fact: history and events are **rebuilt by comparing snapshots**.

The data moves through the three layers of a **medallion architecture**:

```mermaid
flowchart TB
    subgraph BR["🥉 BRONZE · raw"]
        B["<b>publibike_snapshots</b><br/>one JSON per snapshot"]
    end
    subgraph SI["🥈 SILVER · history"]
        direction LR
        ST["<b>Staging views</b><br/>typed columns"] --> DV["<b>Data Vault 2.0</b><br/>hubs, link, satellites"]
    end
    subgraph GO["🥇 GOLD · Kimball star"]
        direction LR
        DIM["<b>Dimensions</b><br/>stations, bikes"] ~~~ FCT["<b>Facts</b><br/>trips, station capacity"]
    end
    BR ==> SI
    SI ==> GO

    style BR fill:#f3dcc6,stroke:#8c5a2b,stroke-width:2px,color:#000
    style SI fill:#e6e9ee,stroke:#6b7480,stroke-width:2px,color:#000
    style GO fill:#fbefc0,stroke:#a8820a,stroke-width:2px,color:#000
    classDef box fill:#fff,stroke:#555,color:#000
    class B,ST,DV,DIM,FCT box
```

| Layer | Question it answers | Stored as | Written by |
|---|---|---|---|
| 🥉 **Bronze** | What did the source say? | one row per snapshot, untouched | [ingestion](index.md) |
| 🥈 **Silver** | What changed, and when? | views, then insert-only history tables | dbt |
| 🥇 **Gold** | What can I ask? | dimensions and facts | dbt |

## 📌 At a glance

!!! abstract "Where this fits"
    - **Medallion architecture: this repository owns silver and gold.** It reads bronze and never writes to it, so everything it builds can be dropped and rebuilt.
    - **Data Vault 2.0 in silver.** **Hubs** hold business keys, the **link** holds relationships, **satellites** hold history.
    - **Kimball star schema in gold.** Two **dimensions** describe stations and bikes, two **facts** measure trips and capacity.
    - **Events from absence.** A closed station, a departing bike and a trip are deduced from what is **missing** in the next snapshot.
    - **Replayable incremental models.** The same SQL processes the last few minutes or the whole history.

## 🧱 The Data Vault at a glance

Data Vault 2.0 separates three things that change at **different speeds**: what **exists**, what is **connected**, and what **describes** it.

```mermaid
flowchart TB
    L["<b>🔗 lnk_station_bike</b><br/>station_bike_hk<br/>station_hk, bike_hk"]
    HS["<b>🔑 hub_stations</b><br/>station_hk<br/>station_id"]
    SE["<b>🕒 sat_station_bike_eff</b><br/>observed_at<br/>status"]
    HB["<b>🔑 hub_bikes</b><br/>bike_hk<br/>bike_id"]
    SS["<b>🕒 sat_stations</b><br/>observed_at<br/>name, address, position<br/>status"]
    SB["<b>🕒 sat_bikes</b><br/>observed_at<br/>bike_range"]

    L --- HS
    L --- SE
    L --- HB
    HS --- SS
    HB --- SB

    classDef hub fill:#cfe6fb,stroke:#1f5f99,stroke-width:2px,color:#000
    classDef link fill:#f9d0d0,stroke:#a33333,stroke-width:2px,color:#000
    classDef sat fill:#fdf0bd,stroke:#a8820a,stroke-width:2px,color:#000
    class HS,HB hub
    class L link
    class SS,SB,SE sat
```

🔑 **Hubs** in blue, 🔗 the **link** in red, 🕒 **satellites** in yellow, with their main columns.

| Object | Holds | Key | A row is added when |
|---|---|---|---|
| **Hub** | the business key | hash of the key | a station or bike is **seen for the first time** |
| **Link** | a relationship | hash of both keys | a bike meets a station **for the first time** |
| **Satellite** | descriptive history | parent hash + `observed_at` | an attribute **changes** |
| **Effectivity satellite** | the life of a relationship | link hash + `observed_at` | a bike **arrives** or **leaves** |

- **Hash keys** are `md5` of the business keys, so each model computes them **on its own**, with no lookup and no sequence: the link does not wait for the hubs.
- A **hashdiff**, the `md5` of the descriptive columns, turns "did anything change?" into **one comparison**.

## 🔄 One run, step by step

Cloud Scheduler starts a Cloud Run Job, which runs `dbt build`: models are built and **tested in dependency order**.

```mermaid
sequenceDiagram
    autonumber
    participant S as Cloud Scheduler
    participant J as dbt (Cloud Run Job)
    participant B as BigQuery bronze
    participant V as BigQuery silver
    participant G as BigQuery gold

    S->>J: start the job (every 15 min)
    J->>B: read the new snapshots through staging views
    J->>V: merge hubs, link, satellites
    J->>V: test keys, relationships, statuses
    J->>G: build dimensions and facts
    J->>G: test
```

### 📥 1. Staging: from JSON to columns

Three **views** turn the JSON payload into typed columns. They store nothing and hold no business logic.

| View | One row per | Content |
|---|---|---|
| `stg_snapshots` | snapshot | ids and times only, **never reads the payload** |
| `stg_stations` | station and snapshot | number, name, address, coordinates, bike counts |
| `stg_station_bikes` | bike, station and snapshot | bike id and range |

A date filter on a view reaches the bronze partitions: filtering on one day scans **under 200 MB** instead of **10.4 GB**.

### 🗄️ 2. Data Vault: from snapshots to history

The models, in order:

1. **Hubs** (`hub_stations`, `hub_bikes`)
    - Group the recent snapshots by business key and keep the **first time seen**.
    - Insert only the keys that are **not there yet**.
2. **Link** (`lnk_station_bike`)
    - One row per bike and station **pair**, the first time the bike shows up there. Three visits are still **one row**.
3. **Station history** (`sat_stations`)
    - Mark every listed station `active`.
    - A station present in one snapshot and **missing from the next** gets a `closed` row.
    - Keep a row only when the status or a detail **differs** from the previous one.
4. **Bike history** (`sat_bikes`)
    - Keep a row for a new bike, then only when its **range changes**.
    - No `closed` status: a missing bike is usually just being ridden.
5. **Effectivity** (`sat_station_bike_eff`)
    - `active` when a bike **appears** at a station, `closed` when it is **gone** from it in the next snapshot.

!!! warning "Failure rule"
    A failed model or test fails the Cloud Run execution. The next run starts again from what the tables already contain.

### 🗄️ 3. Gold: what gets queried

| Table | One row per | Built from |
|---|---|---|
| `dim_stations` | **active** station (1,682) | hub and latest station history |
| `dim_bikes` | **every** bike ever seen | hub, latest range, open effectivity |
| `fct_station_capacity` | station and snapshot | `stg_stations` |
| `fct_trips` | completed trip | a `closed` event followed by the bike's next `active` |

- A station that closed **leaves** `dim_stations` but stays in the vault.
- A bike that is at no station **stays** in `dim_bikes`, with no current station and `is_available = false`. The source gives **no reason**: ride, repair, relocation and withdrawal look the same.

!!! warning "Failure rule"
    Times are snapshot times, so a trip is accurate to **5 minutes**. A bike not yet returned is **not a trip** yet.

## 🔍 Data examples: one bike, one station

The same **e-bike `000918e`** followed through the model, around a restaurant station in Montreux. Real rows, times in UTC, station names and hash keys shortened.

### 1. Hubs and link: what exists

| Table | Row |
|---|---|
| `hub_bikes` | bike `000918e` (`a1913fef…`), first seen **Oct 11** |
| `hub_stations` | station **1820 Restaurant** (`6c397f39…`), first seen **Oct 11** |
| `lnk_station_bike` | these two met (`dab4e7ca…`), first time **Nov 8** |

### 2. Effectivity satellite: where the bike was

| When | What happened | Station | `status` |
|---|---|---|---|
| Nov 7, 12:55 | arrives | Nautic Loisirs | `active` |
| Nov 8, 03:45 | leaves | Nautic Loisirs | `closed` |
| Nov 8, 04:15 | arrives | **1820 Restaurant** | `active` |
| Nov 9, 13:05 | leaves | **1820 Restaurant** | `closed` |
| Nov 9, 13:30 | arrives | Gambetta | `active` |

### 3. Bike satellite: its battery over time

| When | `bike_range` |
|---|---|
| Dec 6, 12:20 | 56-60 km |
| Dec 6, 22:50 | 51-55 km |
| Dec 7, 00:55 | 41-45 km |

### 4. Station satellite: a station's life

The Montreux station never changed: **one row** in 10 weeks. A station in Basel shows the three cases:

| When | `station_name` | `status` | Meaning |
|---|---|---|---|
| Oct 11 | Kannenfeldplatz - Basel | `active` | first seen |
| Nov 2, 07:30 | Kannenfeldplatz - Basel | `closed` | gone from the feed |
| Nov 2, 14:35 | Ausser Betrieb wegen Bauarbeiten - Kannenfeldplatz - Basel | `active` | back, renamed "out of service for construction" |

### 5. Gold: the trips

Each departure followed by the next arrival becomes **one row** of `fct_trips`:

| Trip | From | To | Left | Arrived | Minutes |
|---|---|---|---|---|---|
| 1 | Nautic Loisirs | 1820 Restaurant | Nov 8, 03:45 | Nov 8, 04:15 | **30** |
| 2 | 1820 Restaurant | Gambetta | Nov 9, 13:05 | Nov 9, 13:30 | **25** |

The star schema answers it with **two joins**:

```sql
SELECT a.station_name AS from_station, b.station_name AS to_station,
       started_at, ended_at, duration_minutes
FROM gold.fct_trips AS t
JOIN gold.dim_stations AS a ON a.station_id = t.start_station_id
JOIN gold.dim_stations AS b ON b.station_id = t.end_station_id
WHERE t.bike_id = '000918e'
  AND t.started_at BETWEEN '2026-11-08' AND '2026-11-10'
ORDER BY started_at
```

### 6. Gold: current state and capacity

| `dim_bikes` | |
|---|---|
| `bike_id` | 000918e |
| `bike_range` | 41-45 km |
| current station | 1820 Restaurant |
| `is_available` | true |

`fct_station_capacity`, same station:

| When | Bikes | Electric | Standard |
|---|---|---|---|
| Dec 10, 11:45 | 3 | 2 | 1 |
| Dec 10, 11:50 | 3 | 2 | 1 |

## 🧩 Design choices

### 1. Data Vault 2.0 in silver

Stations are renamed, close and come back, and bikes move all day. Data Vault brings:

- **Full history, auditable.** Changes are **added, never overwritten**, so any past state can be queried.
- **Change tolerance.** A new source can add its own **satellite** to an existing hub, without reshaping the other tables.
- **Independent loading.** Hash keys let hubs, link and satellites be built **separately**.

The price is **more tables and joins**, which is why nobody queries the vault directly. Bike counts stay **out of it**: they change all the time and would bury the real changes.

### 2. Kimball star schema in gold

| Table | Kimball role | Grain |
|---|---|---|
| `dim_stations` | dimension, current state | one **active** station (**1,682**) |
| `dim_bikes` | dimension, current state | one bike **ever seen** |
| `fct_trips` | **transaction** fact | one completed trip |
| `fct_station_capacity` | **periodic snapshot** fact | one station per snapshot |

- **Simple to query:** a fact joins its dimension **directly**, without knowing the vault.
- **History stays in silver:** the dimensions keep only the latest values (**type 1**), and join on the business keys.
- **Trade-off:** a closed station leaves `dim_stations`, so an inner join **drops its past trips**. Use a left join to keep them.

### 3. Two windows over bronze

Reading the payload history again at every run is what costs money. Every model stops at the same cutoff, **2 minutes before the run starts**, so models running in parallel see the same snapshots.

| Window | Used by | Reads | Why |
|---|---|---|---|
| Fixed lookback | hubs | the last **2 hours** | new keys are rare, so a watermark would sit far in the past. Hub re-reads had reached about **55%** of the BigQuery bill |
| Watermark | link, satellites, capacity | everything since the last row | catches up by itself after a pause |

The trade-off of the fixed lookback: after a longer pause, a key that appeared and vanished in the gap is only recovered by a **full refresh**.

### 4. Two timestamps, two jobs

- **`observed_at`**, when the snapshot was taken, orders the changes and partitions the tables.
- **`ingested_at`**, when it was loaded, drives the incremental watermark: a snapshot that arrives **late** is still picked up.

A late snapshot is compared with the latest row rather than its real predecessor. A full refresh replays everything in order and corrects it.

### 5. The bike drives the relationship

A bike can only be in **one place**, but the source sometimes lists it at **two stations at once** (about 1 snapshot in 700). The bike is kept where it was **last seen**, in the effectivity and bike satellites. The hubs and the link still record both.

### 6. Everything is rebuildable

A **full refresh** drops and rebuilds silver and gold from bronze. The incremental SQL and the rebuild are the **same code**, and a schema change makes an incremental run **fail** rather than leave empty history.

## 🛠️ Supporting practices

- **Tests on every run:** unique and non-null keys, relationships from link and satellites to their parents, `active` or `closed` as the only statuses.
- **Partitioning and clustering:** satellites and facts are partitioned by day; hubs and the link use neither.
- **Delivery:** CI/CD, environments and testing follow the platform-wide best practices.

Where the snapshots come from: [Ingestion](index.md).
