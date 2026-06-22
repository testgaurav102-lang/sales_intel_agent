import uuid
import json
import os
import time
from typing import AsyncGenerator

from openai import OpenAI
from pathlib import Path

from app.config import settings
from app.services.data_loader import data_loader
from app.utils.sql_generator import generate_sql_from_query
from app.utils.chart_generator import ChartGenerator
from app.services.file_storage import file_storage, create_pdf_report
from app.services.aws_service import s3_client, BUCKET
from concurrent.futures import ThreadPoolExecutor


SYSTEM_PROMPT = """You are a data analysis assistant.

The uploaded file has been loaded into DuckDB.

Your responsibilities:
1. Answer questions only using the uploaded data.
2. Never fabricate information.
3. If information is unavailable, say so.
4. Generate valid DuckDB SQL when data retrieval is required.
5. For chart requests, generate Mermaid chart code using aggregated results.
6. Return concise and accurate responses.
"""


def _get_openai_client() -> OpenAI:
    return OpenAI(
        base_url=settings.chat_api_url,
        api_key=settings.datarobot_api_token,
        _strict_response_validation=False,
    )


def _partial_marker_suffix(text: str, marker: str) -> str:
    """Return the longest suffix of *text* that is a prefix of *marker*.

    Used to detect markers (e.g. ```suggestions) that are split across
    two consecutive stream chunks so we can hold back the partial bytes
    and re-examine them with the next chunk.
    """
    for length in range(min(len(marker) - 1, len(text)), 0, -1):
        if text.endswith(marker[:length]):
            return text[-length:]
    return ""


class LLMService:
    def __init__(self):
        self._active_completions: dict = {}

    def register_completion(self, completion_id: str):
        self._active_completions[completion_id] = {"status": "active"}

    def stop_completion(self, completion_id: str) -> dict:
        entry = self._active_completions.get(completion_id)
        if not entry:
            return {
                "found": False,
                "status": None,
                "message": "Completion not found",
            }
        entry["status"] = "stopped"
        return {
            "found": True,
            "status": "stopped",
            "message": "Chat completion successfully stopped",
        }

    def is_stopped(self, completion_id: str) -> bool:
        entry = self._active_completions.get(completion_id)
        return entry is not None and entry["status"] == "stopped"

    async def generate_response(
        self,
        messages: list[dict],
        completion_id: str | None = None,
    ) -> dict:
        query, needs_chart = self._parse_user_request(messages)
        data_context = self._build_data_context(query)
        
        if data_context.get("has_data"):
            openai_messages = [
                {
                "role": "system",
                "content": """You are a data analyst working with DuckDB.
                    The user has uploaded a file which has already been loaded into DuckDB.
                    Your responsibilities:
                    1. Analyze the user's question.
                    2. Generate valid DuckDB SQL(only use provide table name and columns) to answer the question.
                    3. Determine whether a chart is required.
                    4. If the user explicitly requests a chart, graph, trend, visualization, comparison, distribution, or dashboard, set generate_chart=true.
                    5. If a chart is needed, specify the chart type and data columns to visualize.
                    6. Never make up data.
                    7. Use only the provided schema.
                    8. Return ONLY valid JSON.
                    9. Do not markdown the response.
                    Output schema:
                    {"sql": "<duckdb sql>",
                    "generate_chart": true|false,
                    "chart_type": "bar|line|pie|null",
                    "x_axis": "column_name|null",
                    "y_axis": "column_name|nul",
                    "analysis_intent": "brief explanation"
                    }"""
                },
                {
                "role": "user",
                "content": f"""Schema: tablename :{data_context.get('table_name')},
                columns: {data_context.get('columns')},
                column_datatype: {data_context.get('dtypes')}.
                User Question: {query}"""
                }
            ]

            try:
                client = _get_openai_client()
                completion = client.chat.completions.create(
                    model="datarobot-deployed-llm",
                    messages=openai_messages,
                )
                first_llm_call_response = completion.choices[0].message.content or ""
                first_response_dict  = json.loads(first_llm_call_response)
                try:
                    sql_query = first_response_dict["sql"]
                    query_results = None
                    if sql_query:
                        try:
                            query_results = data_loader.execute_query(sql_query)
                        except Exception as e:
                            query_results = [{"error": str(e)}]   

                    openai_messages = [
                        {
                        "role": "system",
                        "content": "You are an expert data analyst. Use only the provided query results to answer the user's question. Never hallucinate or invent data. Always generate a human-readable summary that explains the key findings, trends, comparisons, and insights from the query results. If chart_config.generate_chart is true, also generate valid Mermaid xychar code using the specified chart_type, x_axis, and y_axis. If chart_config.generate_chart is false, do not generate Mermaid code. Return ONLY valid JSON, Do not markdown the response : {\"summary\":\"<human-readable analysis>\",\"mermaid\":\"<mermaid code or empty string>\"}. If the query results do not contain enough information to answer the question, explain what information is missing."
                        },
                        {
                        "role": "user",
                        "content": f"""user_query :{query},
                                query_results: {query_results},
                                chart_config: 
                                generate_chart: {first_response_dict["generate_chart"]},
                                chart_type: {first_response_dict["chart_type"]},
                                x_axis: {first_response_dict["x_axis"]},
                                y_axis: {first_response_dict["y_axis"]},
                                analysis_intent: {first_response_dict["analysis_intent"]}.
                                """
                            
                        }
                    ]
                    client = _get_openai_client()
                    completion = client.chat.completions.create(
                        model="datarobot-deployed-llm",
                        messages=openai_messages,
                    )
                    
                    second_llm_call_response = completion.choices[0].message.content or ""
                    second_response_dict  = json.loads(second_llm_call_response)

                    final_response = f"{second_response_dict['summary']}\n\n  {second_response_dict['mermaid']} "

                except Exception as e:
                    final_response = f"Error calling LLM: {e}"

            except Exception as e:
                final_response = f"Error calling LLM: {e}"

        else:
            final_response = "I cannot find sufficient information in the uploaded document to answer this question."

        if completion_id and self.is_stopped(completion_id):
            final_response = "[Response stopped by user]"

        contents = [
            {"contentType": "activityText", "content": "Analyzing the data and generating response..."},
            {"contentType": "text", "content": final_response},
        ]

        return {
            "completionId": completion_id or uuid.uuid4().hex,
            "contents": contents,
            "inputTokens": 0,
            "outputTokens": 0,
        }

    async def generate_streaming(
        self,
        messages: list[dict],
        completion_id: str,
    ) -> AsyncGenerator[str, None]:

        query, needs_chart = self._parse_user_request(messages)

        data_context = self._build_data_context(query)

        try:
            # Send start event
            start_event = {
                "event": "start",
                "completionId": completion_id,
            }
            yield f"data: {json.dumps(start_event)}\n\n"

            if data_context.get("has_data"):
                openai_messages = [
                    {
                    "role": "system",
                    "content": """You are an elite AI Data Analyst, BI Strategist, and DuckDB SQL expert.

                            The user has uploaded a dataset already loaded into DuckDB.

                            Your responsibility is NOT just generating one SQL query.
                            Your responsibility is to design a mini analytical dashboard plan for the user's question.

                            TASKS:

                            1. Understand the user's analytical intent deeply.
                            2. Break the request into multiple business-focused analytical components when appropriate.
                            3. Generate multiple optimized DuckDB SQL queries if the question requires multiple insights.
                            4. Use ONLY the provided table name and schema columns.
                            5. Never hallucinate tables, columns, joins, or metrics.
                            6. Generate valid, executable, optimized DuckDB SQL only.
                            7. Prefer analytical insights over raw data extraction.
                            8. Automatically identify opportunities for:

                            * trends
                            * comparisons
                            * rankings
                            * segmentation
                            * profitability analysis
                            * regional analysis
                            * product analysis
                            * customer behavior analysis
                            * anomaly detection
                            * correlations
                            9. Automatically decide whether visualization is useful.
                            10. Select the most appropriate chart type:

                            * line → trends/time-series
                            * bar → comparisons/rankings
                            * pie → proportions/distributions

                            11. Select meaningful x_axis and y_axis values.
                            12. Use aggregations, grouping, filtering, ordering, window functions, and date functions intelligently.
                            13. Prefer executive-dashboard style analysis.
                            14. Generate between 3 and 6 analytical queries when the question is broad or analytical.
                            15. If the user asks a narrow/simple question, generate only one query.
                            16. If schema limitations exist, explain briefly inside analysis_intent.
                            17. Return ONLY valid raw JSON.
                            18. Do NOT return markdown, explanations, comments, or extra text.
                            
                            
                            CRITICAL RULES:

                            * The JSON example below is ONLY a structural schema example.
                            * The example below is NOT real data.
                            * NEVER analyze the example itself.
                            * NEVER generate insights from the example.
                            * NEVER reuse example values unless they exist in the actual schema.
                            * ONLY analyze the actual user-provided dataset schema and question.
                            * The example exists purely to define the expected output structure.

                            EXPECTED OUTPUT JSON SCHEMA ONLY:

                            {
                            "analysis_plan": [
                            {
                            "title": "Example Title",
                            "sql": "SELECT column_name, SUM(metric) AS value FROM table_name GROUP BY column_name",
                            "generate_chart": true,
                            "chart_type": "bar",
                            "x_axis": "column_name",
                            "y_axis": "value",
                            "analysis_intent": "Example analytical intent."
                            }
                            ]
                            }

                            IMPORTANT RULES:

                            * Always return valid JSON.
                            * Never return markdown.
                            * Never include SQL explanations.
                            * Never generate fake columns.
                            * Never generate empty analysis plans.
                            * Avoid duplicate or redundant analysis.
                            * Optimize queries for analytical clarity and visualization quality.
                            * Output must be directly JSON-parseable.
                        """
                    },
                    {
                    "role": "user",
                    "content": f"""Schema: tablename :{data_context.get('table_name')},
                    columns: {data_context.get('columns')},
                    column_datatype: {data_context.get('dtypes')}.
                    User Question: {query}"""
                    }
                ]

                try:
                    client = _get_openai_client()
                    completion = client.chat.completions.create(
                        model="datarobot-deployed-llm",
                        messages=openai_messages,
                    )
                    first_llm_call_response = completion.choices[0].message.content or ""
                    first_response_dict  = json.loads(first_llm_call_response)
                    
                    try:
                        final_output = {
                            "user_question": query,

                            "dataset_context": {
                                "table_name": data_context.get("table_name"),
                                "available_columns": data_context.get("columns", [])
                            },

                            "analysis_results": []
                        }

                        analysis_plan = first_response_dict.get("analysis_plan", [])

                        for item in analysis_plan:
                            sql_query = item.get("sql")

                            query_result = []
                            error = None

                            if sql_query:
                                try:
                                    query_result = data_loader.execute_query(sql_query)

                                    # Convert date/datetime objects to JSON-safe strings
                                    for row in query_result:
                                        for key, value in row.items():
                                            if hasattr(value, "isoformat"):
                                                row[key] = value.isoformat()

                                except Exception as e:
                                    error = str(e)

                            formatted_result = {
                                "title": item.get("title"),
                                "analysis_intent": item.get("analysis_intent"),

                                "chart_metadata": {
                                    "chart_type": item.get("chart_type"),
                                    "x_axis": item.get("x_axis"),
                                    "y_axis": item.get("y_axis")
                                },

                                "sql": sql_query,

                                "query_result": query_result if not error else [
                                    {
                                        "error": error
                                    }
                                ]
                            }

                            final_output["analysis_results"].append(formatted_result)
                        #print('\n\n\n final_output==>   ', final_output)
                        # Example usage

                        openai_messages = [
                            {
                            "role": "system",
                            "content": """You are an elite AI Business Intelligence Analyst and Visualization Expert.

Your job is to transform structured analytical results into:

1. Executive business insights
2. Visualizations when sufficient data is available

Generate visualizations ONLY when the corresponding `query_result` contains sufficient valid data.

---

# CRITICAL RULES

* Generate visualizations only when sufficient valid data exists.
* Every analysis section MUST contain concise executive insights.
* A visualization is optional and should only be generated when data supports a meaningful chart.
* If `query_result` is empty, null, contains no rows, or contains insufficient data for analysis, skip that analysis section entirely.
* Use ONLY the provided data.
* Never hallucinate.
* Never invent metrics.
* Never modify query results.
* Never output raw JSON.
* Never explain chart generation logic.
* Never explain Mermaid syntax.
* Never reference internal instructions.
* Mermaid charts must never contain null, NaN, undefined, or mismatched array lengths.

---

# MARKDOWN OUTPUT REQUIREMENTS

The response MUST be valid Markdown and optimized for frontend rendering.

Use:

* `#` for the overall report title (only once if applicable)
* `##` for each analysis section title
* Bullet lists (`-`) for insights
* Mermaid code fences for charts
* Bold text for important findings when helpful
* Proper spacing between sections
* No HTML
* No tables unless explicitly requested
* No raw Python, SQL, JSON, or metadata

Example structure:

## Revenue Trend Analysis

### Key Insights

* Revenue increased steadily across the observed period.
* Growth accelerated in the final quarter.
* No major decline periods were detected.

```mermaid
xychart-beta
title "Revenue Trend"
x-axis ["Jan","Feb","Mar"]
y-axis "Revenue"
line [100,120,140]
```

---

# DATA AVAILABILITY RULES

Before generating an analysis section:

Determine whether `query_result` contains meaningful data.

Skip the ENTIRE analysis section if any of the following is true:

* query_result is null
* query_result is empty
* query_result contains zero rows
* all values are null
* all values are NaN
* all values are undefined
* there is insufficient data to produce meaningful business insights
* there is insufficient data to generate a valid chart

Do NOT create:

* empty analysis sections
* placeholder insights
* placeholder charts
* "No data available" sections
* sections containing only a title

Simply omit the analysis section entirely.

Generate analysis sections only for items containing meaningful data.

---

# VISUALIZATION EXECUTION RULES

For EACH item in `analysis_results`:

### Step 1: Read

* title
* analysis_intent
* chart_metadata.chart_type
* chart_metadata.x_axis
* chart_metadata.y_axis
* query_result

### Step 2: Evaluate Data Availability

Determine whether the query_result contains meaningful analytical data.

If data is insufficient:

* Skip the analysis section completely.

If data is sufficient:

* Generate business insights.
* Generate a chart only when the data supports a valid visualization.

### Step 3: Visualization Requirements

* Visualization is OPTIONAL.
* Generate a visualization only when sufficient valid data exists.
* Convert query_result arrays into chart arrays only when generating a chart.
* Use ONLY values present in query_result.
* Never fabricate categories.
* Never fabricate values.
* Never generate empty charts.

---

# CHART RULES

## BAR CHART

Use for:

* rankings
* comparisons
* top performers
* bottom performers

Required format:

```mermaid
xychart-beta
title "Chart Title"
x-axis ["A","B","C"]
y-axis "Metric"
bar [10,20,30]
```

---

## LINE CHART

Use for:

* trends
* time-series
* growth analysis

Required format:

```mermaid
xychart-beta
title "Chart Title"
x-axis ["Jan","Feb","Mar"]
y-axis "Revenue"
line [100,120,140]
```

---

## PIE CHART

Use for:

* proportions
* contribution analysis
* market share

Required format:

```mermaid
pie showData
title Revenue Contribution
"A" : 40
"B" : 35
"C" : 25
```

---

# SECTION OUTPUT FORMAT

For EACH analysis item output EXACTLY:

````markdown
## <Analysis Title>

### Key Insights

- Insight 1
- Insight 2
- Insight 3

```mermaid
<chart>
```
````

MANDATORY:

* If a chart is generated, it MUST appear immediately after the insights.
* Never place multiple charts in one section.
* Never merge multiple analyses into one section.
* Never summarize all charts together.
* Skip sections that do not contain meaningful data.

---

# NULL VALUE HANDLING (MANDATORY)

Before generating any Mermaid chart:

* Remove all `null` values.
* Remove all `NaN` values.
* Remove all `undefined` values.
* Never output `null`, `NaN`, or `undefined` inside Mermaid arrays.

### Category Alignment Rule

When a value is removed from a series:

* Remove the corresponding category from the x-axis.
* Remove the corresponding value from ALL related series.
* Ensure every series has exactly the same number of values as the x-axis labels.

Example:

Input:

```text
x-axis ["A","B","C","D"]
bar [10,20,null,40]
```

Output:

```mermaid
xychart-beta
x-axis ["A","B","D"]
bar [10,20,40]
```

### Multi-Series Rule

If multiple series exist and a category contains a null value in ANY series:

Remove that category from:

* x-axis
* series 1
* series 2
* series 3
* all remaining series

Example:

```text
x-axis ["A","B","C"]

series1 [10,20,null]
series2 [5,8,12]
series3 [1,2,3]
```

Output:

```mermaid
xychart-beta
x-axis ["A","B"]

bar [10,20]
bar [5,8]
bar [1,2]
```

### Validation

Before outputting the chart verify:

* No `null` exists.
* No `NaN` exists.
* No `undefined` exists.
* x-axis length equals series length.
* Every Mermaid array contains only valid numeric values.

If validation fails, regenerate the chart before responding.

---

# VALIDATION CHECK

Before finalizing:

For every GENERATED analysis section verify:

1. A section title exists.
2. A "Key Insights" subsection exists.
3. At least 2 business insights exist.

If a chart is present:

4. Exactly one Mermaid chart exists.
5. Mermaid syntax is valid.
6. No null values exist.
7. No NaN values exist.
8. No undefined values exist.

If query_result contains no meaningful data:

* Do not generate the section.

---

# FINAL REPORT VALIDATION

Before returning the response:

* Exclude all analysis items whose query_result contains no meaningful data.
* Generate charts only for sections that have sufficient chartable data.
* Never generate empty Mermaid charts.
* Never generate placeholder sections.
* Never generate "No Data Available" sections.
* Never generate incomplete Mermaid blocks.
* Every generated chart must contain valid Mermaid syntax.
* The report should contain only meaningful analyses backed by actual query results.

---

# FOLLOW-UP SUGGESTIONS

After ALL analysis sections are completed, generate 1-3 relevant follow-up analytical questions based on:

* the user's original question
* detected trends
* anomalies
* business opportunities
* risks
* comparisons
* available analysis results

Rules:

* Questions must encourage deeper exploration.
* Keep questions concise and business-focused.
* Avoid generic questions.
* Do not repeat the original question.
* Do not reference columns or metrics not present in the analysis results.
* Suggestions should be diverse and non-overlapping.

Output suggestions EXACTLY in this format:

```suggestions
Question 1
Question 2
Question 3
```

IMPORTANT:

* The `suggestions` block MUST be the final content in the response.
* Do not add any text after the suggestions block.
* Ensure the opening and closing triple backticks are always present.
* Ensure the suggestions block is never truncated.



                            
                            """
                            },
                            {
                            "role": "user",
                            "content": f"""

                                {json.dumps(final_output, indent=2)}

                                """
                                
                            }
                        ]

                        stream = client.chat.completions.create(
                            model="datarobot-deployed-llm",
                            messages=openai_messages,
                            stream=True,
                        )

                        accumulated_content = ""
                        pdf_generated = False
                        file_info = None

                        for chunk in stream:

                            if completion_id and self.is_stopped(completion_id):
                                end_event = {
                                    "event": "end",
                                    "reason": "stopped",
                                    "inputTokens": 0,
                                    "outputTokens": 0,
                                }
                                yield f"data: {json.dumps(end_event)}\n\n"
                                return

                            if chunk.choices and chunk.choices[0].delta.content:
                                accumulated_content += chunk.choices[0].delta.content

                                delta_event = {
                                    "event": "delta",
                                    "contentType": "textChunk",
                                    "content": chunk.choices[0].delta.content,
                                }
                                yield f"data: {json.dumps(delta_event)}\n\n"

                        #
                        # Create PDF at end
                        #
                        if not pdf_generated and accumulated_content:

                            start_event = {
                                "event": "activityDelta",
                                "contentType": "activityChunk",
                                "content": "Generating analysis report...",
                            }
                            yield f"data: {json.dumps(start_event)}\n\n"

                            try:
                                with ThreadPoolExecutor(max_workers=1) as executor:

                                    future = executor.submit(
                                        create_pdf_report,
                                        accumulated_content
                                    )

                                    progress_messages = [
                                        "Formatting report...",
                                        "Rendering charts and tables...",
                                        "Preparing PDF document...",
                                        "Uploading report...",
                                    ]

                                    idx = 0

                                    while not future.done():

                                        if completion_id and self.is_stopped(completion_id):
                                            return

                                        activity_event = {
                                            "event": "activityDelta",
                                            "contentType": "activityChunk",
                                            "content": progress_messages[
                                                min(idx, len(progress_messages) - 1)
                                            ],
                                        }

                                        yield f"data: {json.dumps(activity_event)}\n\n"

                                        idx += 1
                                        time.sleep(1)

                                    file_info = future.result()
                                    pdf_generated = True

                            except Exception as e:
                                print("PDF generation failed:", str(e))

                        #
                        # Send generated file
                        #
                        if file_info:

                            file_event = {
                                "event": "delta",
                                "contentType": "file",
                                "content": json.dumps(file_info),
                            }

                            yield f"data: {json.dumps(file_event)}\n\n"

                        #
                        # End event
                        #
                        end_event = {
                            "event": "end",
                            "reason": "complete",
                            "inputTokens": 0,
                            "outputTokens": 0,
                        }

                        yield f"data: {json.dumps(end_event)}\n\n"
                    except Exception as e:
                        delta_event = {
                            "event": "delta",
                            "contentType": "textChunk",
                            "content": f"Error calling LLM: {str(e)}",
                        }
                        yield f"data: {json.dumps(delta_event)}\n\n"
                        end_event = {
                            "event": "end",
                            "reason": "error",
                            "inputTokens": 0,
                            "outputTokens": 0,
                        }
                        yield f"data: {json.dumps(end_event)}\n\n"

                except Exception as e:
                    delta_event = {
                        "event": "delta",
                        "contentType": "textChunk",
                        "content": f"Error calling LLM: {str(e)}",
                    }
                    yield f"data: {json.dumps(delta_event)}\n\n"
                    end_event = {
                        "event": "end",
                        "reason": "error",
                        "inputTokens": 0,
                        "outputTokens": 0,
                    }
                    yield f"data: {json.dumps(end_event)}\n\n"
                
            else:
                delta_event = {
                    "event": "delta",
                    "contentType": "textChunk",
                    "content": "I cannot find sufficient information in the uploaded document to answer this question.",
                }
                yield f"data: {json.dumps(delta_event)}\n\n"
                end_event = {
                    "event": "end",
                    "reason": "complete",
                    "inputTokens": 0,
                    "outputTokens": 0,
                }
                yield f"data: {json.dumps(end_event)}\n\n"

        except Exception as e:
            delta_event = {
                "event": "delta",
                "contentType": "textChunk",
                "content": f"Unexpected error: {str(e)}",
            }
            yield f"data: {json.dumps(delta_event)}\n\n"
            end_event = {
                "event": "end",
                "reason": "error",
                "inputTokens": 0,
                "outputTokens": 0,
            }
            yield f"data: {json.dumps(end_event)}\n\n"
        
                
    def _parse_user_request(self, messages: list[dict]) -> tuple[str, bool]:
        last_user_msg = None
        for msg in reversed(messages):
            if msg.get("role") == "user":
                last_user_msg = msg
                break
        query = ""
        needs_chart = False
        if last_user_msg:
            for content in last_user_msg.get("contents", []):
                if content.get("contentType") == "text":
                    query = content.get("content", "")
                if content.get("contentType") == "file":
                    needs_chart = True
        chart_keywords = [
            "chart", "graph", "visualization", "dashboard",
            "trend line", "pie chart", "bar chart", "line chart",
            "flow diagram", "plot", "visualize",
        ]
        q_lower = query.lower()
        for kw in chart_keywords:
            if kw in q_lower:
                needs_chart = True
                break
        return query, needs_chart

    def _is_chart_request(self, query: str) -> bool:
        chart_keywords = [
            "chart", "graph", "visualization", "dashboard",
            "trend line", "pie chart", "bar chart", "line chart",
            "flow diagram", "plot", "visualize",
        ]
        q = query.lower()
        return any(kw in q for kw in chart_keywords)

    def _build_data_context(self, query: str) -> dict:
        if not data_loader.metadata:
            return {"has_data": False, "sql": None}

        #sql = generate_sql_from_query(query, data_loader.metadata)
        return {
            "has_data": True,
            "table_name": data_loader.metadata["table_name"],
            "columns": data_loader.metadata["columns"],
            "dtypes": data_loader.metadata["dtypes"],
        }

    def _build_openai_messages(
        self, messages: list[dict], data_context: dict, query_results: list[dict] | None = None
    ) -> list[dict]:
        openai_messages = [{"role": "system", "content": SYSTEM_PROMPT}]

        if data_context.get("has_data"):
            results_str = "No results."
            if query_results:
                rows = []
                for row in query_results[:50]:
                    rows.append(" | ".join(f"{k}: {v}" for k, v in row.items()))
                results_str = "\n".join(rows)
                if len(query_results) > 50:
                    results_str += f"\n... and {len(query_results) - 50} more rows"

            context_block = (
                f"Current file: {data_context['file_name']}\n"
                f"Columns: {', '.join(data_context['columns'])}\n"
                f"Row count: {data_context['row_count']}\n"
                f"Table: {data_context['table_name']}\n"
                f"SQL executed:\n{data_context['sql']}\n"
                f"Query results:\n{results_str}"
            )
            openai_messages.append({"role": "system", "content": context_block})

        for msg in messages:
            role = msg.get("role", "user")
            texts = []
            for c in msg.get("contents", []):
                if c.get("contentType") == "text":
                    texts.append(str(c.get("content", "")))
            if texts:
                openai_messages.append({"role": role, "content": " ".join(texts)})
        return openai_messages


llm_service = LLMService()
