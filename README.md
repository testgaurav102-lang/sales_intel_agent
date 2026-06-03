# Sales Intel Agent

Enterprise-grade AI Data Analysis Agent with REST APIs, DuckDB-powered data ingestion, and Mermaid chart generation. Built with FastAPI and deployed via a DataRobot OpenAI-compatible LLM endpoint.

## Architecture

```
┌─────────────┐     ┌──────────────┐     ┌─────────────┐
│  Client App  │────▶│  FastAPI App │────▶│  DuckDB     │
│  (REST API)  │◀────│  (Routers)   │◀────│  (In-Memory)│
└─────────────┘     └──────┬───────┘     └─────────────┘
                           │
                    ┌──────▼───────┐
                    │  DataRobot   │
                    │  LLM (OAI)   │
                    └──────────────┘
```

**Flow:**
1. Client uploads CSV/XLS/XLSX → loaded into DuckDB (in-memory)
2. Client sends chat message → agent generates SQL → DuckDB executes query
3. For text Q&A → SQL + context sent to DataRobot-deployed LLM for natural language response
4. For chart requests → DuckDB results rendered as Mermaid syntax (bar/line/pie)
5. All responses are grounded strictly in uploaded data — no hallucination

## Project Structure

```
sales_intel_agent/
├── app/
│   ├── main.py                 # FastAPI entry point, CORS, lifespan
│   ├── config.py               # Pydantic-settings (env-based config)
│   ├── models/
│   │   ├── chat.py             # Chat request/response, stop, error schemas
│   │   ├── file.py             # File info schemas
│   │   └── metadata.py         # GET /metadata response model
│   ├── routers/
│   │   ├── metadata.py         # GET /metadata — model/file-type info
│   │   └── chat.py             # POST /chat/completions, POST /{id}/stop, POST /upload
│   ├── services/
│   │   ├── data_loader.py      # File validation, DuckDB ingestion, query execution
│   │   ├── query_engine.py     # QueryEngine — SQL generation templates + NL-to-SQL
│   │   └── llm_service.py      # DataRobot OpenAI client, message building, stop mgmt
│   └── utils/
│       ├── sql_generator.py    # Natural-language to DuckDB SQL translation
│       └── chart_generator.py  # Mermaid chart rendering (bar/line/pie/flow)
├── uploads/                    # Uploaded file storage
├── pyproject.toml              # Project metadata & dependencies
├── requirements.txt            # Pip requirements
└── .env.example                # Environment variable template
```

## API Reference

### Authentication

All endpoints require a `Bearer` token passed via the `Authorization` header or `authorization` query parameter.

### GET /metadata

Returns supported models, file types, and capabilities.

**Response:**
```json
{
  "modelsSupported": [
    { "modelName": "datarobot-deployed-llm", "modes": ["quick_search", "reasoning"], "defaultMode": "quick_search" }
  ],
  "defaultModel": "datarobot-deployed-llm",
  "supportsFileUpload": true,
  "fileTypes": [
    { "extension": "csv", "mimeType": "text/csv", "maxSizeInBytes": 5242880 },
    { "extension": "xls", "mimeType": "application/vnd.ms-excel", "maxSizeInBytes": 5242880 },
    { "extension": "xlsx", "mimeType": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", "maxSizeInBytes": 5242880 }
  ],
  "maxFileUploadCount": 1,
  "supportsStreaming": true
}
```

### POST /upload

Upload a CSV, XLS, or XLSX file for analysis.

**Request:** `multipart/form-data` with a `file` field.

**Response:**
```json
{
  "status": "success",
  "file_name": "sales_2024.csv",
  "columns": ["region", "product", "revenue", "date"],
  "row_count": 1500,
  "dtypes": { "region": "object", "product": "object", "revenue": "float64", "date": "object" }
}
```

### POST /chat/completions

Send a conversational query. Supports multi-content messages (text, files, citations).

**Request:**
```json
{
  "chatId": "64d5f9e8b3a2c4d1e8f7a123",
  "messageId": "ff3effb6-a8cf-4361-9e80-d3e85db8232f",
  "model": "datarobot-deployed-llm",
  "mode": "quick_search",
  "messages": [
    {
      "role": "system",
      "contents": [{ "contentType": "json", "content": { "aboutUser": "Director of Sales" } }]
    },
    {
      "role": "user",
      "contents": [
        { "contentType": "file", "content": { "fileId": "...", "fileName": "data.csv", "sizeInBytes": 5000 } },
        { "contentType": "text", "content": "What was the total revenue by region?" }
      ]
    }
  ],
  "files": []
}
```

**Response (non-streaming):**
```json
{
  "completionId": "abc123",
  "contents": [
    { "contentType": "activityText", "content": "Analyzing the data and generating response..." },
    { "contentType": "text", "content": "Executed SQL:\n```sql\nSELECT region, SUM(revenue) FROM ...```" },
    { "contentType": "text", "content": "The total revenue by region shows North America leading at $2.4M..." }
  ],
  "inputTokens": 350,
  "outputTokens": 120
}
```

### POST /chat/completions/{completionId}/stop

Cancels an in-progress chat completion (idempotent — returns 200 even if already stopped).

**Response (200):**
```json
{
  "completionId": "abc123",
  "status": "stopped",
  "message": "Chat completion successfully stopped"
}
```

**Error (404):**
```json
{
  "error_code": "COMPLETION_NOT_FOUND",
  "error_message": "The specified completion ID does not exist"
}
```

### GET /health

Health check endpoint.

## Data Flow — Query Processing

```
User Question
      │
      ▼
Parse user intent & check for chart keywords
      │
      ├── Chart request? ──▶ Generate SQL ──▶ Query DuckDB ──▶ Mermaid chart
      │
      └── Text Q&A? ──────▶ Generate SQL ──▶ Query DuckDB ──▶ Build OpenAI messages
                                                                │
                                                                ▼
                                                       DataRobot LLM
                                                          (reasoned response)
```

**Chart keywords detected:** `chart`, `graph`, `visualization`, `dashboard`, `trend line`, `pie chart`, `bar chart`, `line chart`, `flow diagram`, `plot`, `visualize`

## SQL Generation

The `sql_generator.py` module translates natural language queries into DuckDB SQL:

| Query Pattern | SQL Generated |
|---|---|
| "show all rows" | `SELECT * FROM {table}` |
| "count rows" | `SELECT COUNT(*) AS row_count FROM {table}` |
| "total revenue" / "sum sales" | `SELECT SUM("revenue") AS sum_revenue FROM {table}` |
| "average price by region" | `SELECT "region", AVG("price") FROM {table} GROUP BY "region"` |
| "top 10 products by revenue" | `SELECT "product", "revenue" FROM {table} ORDER BY "revenue" DESC LIMIT 10` |
| "trend over time" | `SELECT strftime("date", '%Y-%m') AS period, SUM("revenue") FROM {table} GROUP BY period` |
| "correlation between a and b" | `SELECT CORR("a", "b") AS correlation FROM {table}` |

The `QueryEngine` class (`query_engine.py`) provides additional structured SQL builders:

- `generate_aggregation_sql()` — configurable agg/group/where/order/limit
- `generate_top_n_sql()` — top/bottom N by value
- `generate_trend_sql()` — date-truncated aggregation
- `generate_correlation_sql()` — Pearson correlation
- `generate_summary_sql()` — per-column count/distinct counts

## Chart Generation

When a chart keyword is detected, the agent renders Mermaid syntax directly from DuckDB results — no LLM call needed.

**Bar chart:**
```mermaid
xychart-beta
title "Revenue by Region"
x-axis ["North America","Europe","Asia","LATAM"]
y-axis "Revenue" 0 --> 1000000
bar [950000,720000,540000,310000]
```

**Line chart (trend):**
```mermaid
xychart-beta
title "Revenue Trend"
x-axis ["2024-01","2024-02","2024-03","2024-04"]
y-axis "Revenue" 0 --> 500000
line [320000,380000,410000,450000]
```

**Pie chart:**
```mermaid
pie showData
title Revenue Distribution
"North America" : 950000
"Europe" : 720000
"Asia" : 540000
"LATAM" : 310000
```

**Flow diagram:**
```mermaid
flowchart TD
    A[Upload File] --> B[Load into DuckDB]
    B --> C[Validate Schema]
    C --> D[Execute Query]
    D --> E[Generate Response]
    D --> F{Chart Requested?}
    F -->|Yes| G[Generate Mermaid Chart]
    F -->|No| E
    G --> E
```

## Anti-Hallucination Policy

- All answers must be grounded in uploaded file data and DuckDB query results.
- If no file is uploaded, responses state: *"I cannot find sufficient information in the uploaded document to answer this question."*
- The agent never guesses values, invents rows, or infers missing facts.
- The DataRobot LLM receives the SQL query and its results as system context so its response is constrained to what the data shows.

## Setup

### Prerequisites

- Python ≥ 3.11
- A DataRobot-deployed LLM with an OpenAI-compatible chat endpoint

### Installation

```bash
git clone <repo-url> sales_intel_agent
cd sales_intel_agent

cp .env.example .env
# Edit .env with your DataRobot credentials:
#   DATAROBOT_API_TOKEN=your_token_here
#   CHAT_API_URL=https://your-datarobot-deployment-url/api/v1/chat/completions

python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
```

### Running

```bash
uvicorn app.main:app --reload --host 0.0.0.0 --port 8000
```

The API is available at `{baseUrl}/api/v1`. OpenAPI docs at `http://localhost:8000/docs`.

## Environment Variables

| Variable | Default | Description |
|---|---|---|
| `APP_NAME` | `Sales Intel Agent` | Application name |
| `DEBUG` | `false` | Enable debug mode |
| `BASE_URL` | `http://localhost:8000` | Public base URL |
| `MAX_FILE_SIZE_MB` | `5` | Max upload size in MB |
| `DATAROBOT_API_TOKEN` | — | API token for DataRobot endpoint |
| `CHAT_API_URL` | — | DataRobot OpenAI-compatible endpoint URL |

## Security

- Bearer token required on all endpoints (passed via `Authorization` header).
- File uploads are validated by extension and size before processing.
- The agent does not execute arbitrary code or access external websites.

## Tech Stack

| Component | Technology |
|---|---|
| Web Framework | FastAPI |
| Database | DuckDB (in-memory) |
| Data Processing | pandas, openpyxl, xlrd |
| LLM Client | OpenAI SDK (compatible with DataRobot) |
| Schema Validation | Pydantic v2 |
| Charts | Mermaid (bar/line/pie/flow) |
