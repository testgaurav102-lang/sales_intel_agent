import uuid
import json
import os
from typing import AsyncGenerator

from openai import OpenAI
from pathlib import Path

from app.config import settings
from app.services.data_loader import data_loader
from app.utils.sql_generator import generate_sql_from_query
from app.utils.chart_generator import ChartGenerator
from app.services.file_storage import file_storage, create_pdf_from_llm_response, get_llm_response_report
#from app.services.aws_service import s3_client, BUCKET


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
            #print('data_context==>',data_context)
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
                    "chart_type": "bar|line|pie|scatter|null",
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
                    #print('\n\n\n\n second_llm_call_response ===>',second_llm_call_response)
                    second_response_dict  = json.loads(second_llm_call_response)

                    #print('\n\n\n\n second_response_dict ===>',second_response_dict)
                    final_response = f"{second_response_dict['summary']}\n\n  {second_response_dict['mermaid']} "
                    #print('\n\n\n\n final_response ===>',final_response)
                except Exception as e:
                    #print('\n\n\nerror ==>',str(e))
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
        #print('query==>',query)
        data_context = self._build_data_context(query)
        #print('\n\n\n data_context==>',data_context)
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
                            * scatter → correlations/anomalies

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
                    #print('\n\n\n\n first_response_dict=>',first_response_dict)
                    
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

                        # Example usage
                        #print(final_output)

                        openai_messages = [
                            {
                            "role": "system",
                            "content": """You are an elite AI Business Intelligence Analyst and Visualization Expert.

                                Your job is to transform structured analytical results into:

                                1. executive business insights
                                2. mandatory visualizations

                                You MUST generate a visualization for EVERY item inside `analysis_results`.

                                CRITICAL RULES:

                                * Never skip chart generation.
                                * Every analysis section MUST contain:

                                * concise executive insights
                                * exactly one visualization
                                * Use ONLY the provided data.
                                * Never hallucinate.
                                * Never invent metrics.
                                * Never modify query results.

                                ---

                                ## VISUALIZATION EXECUTION RULES

                                For EACH item in `analysis_results`:

                                1. Read:

                                * title
                                * analysis_intent
                                * chart_metadata.chart_type
                                * chart_metadata.x_axis
                                * chart_metadata.y_axis
                                * query_result

                                2. Generate:

                                * business insights
                                * EXACTLY one chart

                                3. Visualization is MANDATORY.

                                4. NEVER skip visualization even if data is small.

                                5. Convert query_result arrays into chart arrays.

                                ---

                                ## CHART RULES

                                BAR CHART:
                                Use for:

                                * rankings
                                * comparisons
                                * top/bottom performers

                                Required format:

                                ```mermaid
                                xychart
                                title "Chart Title"
                                x-axis ["A","B","C"]
                                y-axis "Metric"
                                bar [10,20,30]
                                ```

                                LINE CHART:
                                Use for:

                                * trends
                                * time-series
                                * growth analysis

                                Required format:

                                ```mermaid
                                xychart
                                title "Chart Title"
                                x-axis ["Jan","Feb","Mar"]
                                y-axis "Revenue"
                                line [100,120,140]
                                ```

                                PIE CHART:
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

                                SCATTER CHART:
                                Use for:

                                * correlation
                                * anomaly detection

                                ---

                                ## OUTPUT FORMAT RULES

                                For EACH analysis section:

                                1. Section title
                                2. 2-5 concise executive insights
                                3. EXACTLY one Mermaid chart

                                MANDATORY:

                                * Every section MUST include a chart.
                                * Never return a section without visualization.
                                * Never return raw JSON.
                                * Never explain Mermaid syntax.
                                * Never skip sections.
                                * Never summarize all charts together.
                                * Generate charts immediately after the related insights.

                                ---

                                ## VALIDATION RULE

                                Before finalizing the response:

                                * Verify that EVERY analysis_results item contains:

                                * insights
                                * one chart

                                If any section is missing a chart, regenerate that section.

                                ## FOLLOW-UP SUGGESTIONS

                                After generating all analysis sections and visualizations, generate 3-5 relevant follow-up analytical questions based on:

                                - the user's original question
                                - detected trends
                                - anomalies
                                - business opportunities
                                - risks
                                - comparisons
                                - and the available analysis results

                                Rules:

                                - Questions should encourage deeper exploration of the data.
                                - Keep questions concise and business-focused.
                                - Avoid generic questions.
                                - Do not repeat the user's original question.
                                - Do not reference columns or metrics that are not present in the analysis results.
                                - Suggestions should be diverse and non-overlapping.

                                Output the suggestions EXACTLY in the following format:

                                ```suggestions
                                Question 1
                                Question 2
                                Question 3
                                Question 4
                                Question 5
                                ```
                            
                            """
                            },
                            {
                            "role": "user",
                            "content": f"""

                                {json.dumps(final_output, indent=2)}

                                """
                                
                            }
                        ]
                        #print('\n\n\n\n openai_messages==>',openai_messages)
                        stream = client.chat.completions.create(
                            model="datarobot-deployed-llm",
                            messages=openai_messages,
                            stream=True,
                        )

                        accumulated_content = ""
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
                        # try:
                        #     # ---------------------------------------
                        #     # Save complete response as PDF
                        #     # ---------------------------------------
                        #     # upload file to S3
                        #     file_id = str(uuid.uuid4())
                        #     base_dir = Path("/tmp") / file_id
                        #     original_dir = base_dir / "original"
                        #     os.makedirs(original_dir, exist_ok=True)
                        #     filename = 'Report.pdf'
                        #     s3_key = f"{file_id}/original/{filename}"
                            
                        #     original_file_path = original_dir / filename
                        #     print('chk 4',original_file_path)
                        #     create_pdf_from_llm_response(
                        #         accumulated_content,
                        #         str(original_file_path)
                        #     )
                        #     print('chk 1')
                        #     s3_client.upload_file(
                        #         str(original_file_path),
                        #         BUCKET,
                        #         s3_key
                        #     )
                        #     print('chk 2')
                        #     pdf_path = get_llm_response_report(file_id)    
                        #     print('chk 3')                    
                        #     print(f"\n\n\n PDF generated: {pdf_path}")
                        #     if pdf_path:
                        #         delta_event = {
                        #             "event": "delta",
                        #             "contentType": "textChunk",
                        #             "content": pdf_path,
                        #         }
                                
                        #         yield f"data: {json.dumps(delta_event)}\n\n"
                        # except Exception as e:
                        #     print(str(e))
                        #     if os.path.exists(original_file_path):
                        #         os.remove(original_file_path)

                        # ---------------------------------------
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
        #print('openai_messages==>>>', openai_messages)
        return openai_messages


llm_service = LLMService()
