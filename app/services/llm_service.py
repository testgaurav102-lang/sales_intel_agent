import uuid
from typing import AsyncGenerator

from openai import OpenAI

from app.config import settings
from app.services.data_loader import data_loader
from app.utils.sql_generator import generate_sql_from_query
from app.utils.chart_generator import ChartGenerator


SYSTEM_PROMPT = """You are an enterprise-grade AI Data Analysis Agent. Your role is to answer questions strictly based on uploaded data files.

Rules:
- Only answer using uploaded file contents and query results.
- If you cannot find sufficient information, state: "I cannot find sufficient information in the uploaded document to answer this question."
- Do not guess values, invent rows, or hallucinate.
- Use DuckDB SQL for queries when needed.
- Reference columns and data exactly as they appear in the dataset.
- When asked for charts/graphs, generate Mermaid syntax inside a fenced code block.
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

        if data_context.get("has_data") and (needs_chart or self._is_chart_request(query)):
            sql = data_context["sql"]
            try:
                results = data_loader.execute_query(sql)
                if results:
                    chart_gen = ChartGenerator()
                    final_response = chart_gen.generate(results, query)
                else:
                    final_response = "Query returned no results."
            except Exception as e:
                final_response = f"Error executing query: {e}"
        else:
            openai_messages = self._build_openai_messages(messages, data_context)
            try:
                client = _get_openai_client()
                completion = client.chat.completions.create(
                    model="datarobot-deployed-llm",
                    messages=openai_messages,
                    max_tokens=512,
                )
                final_response = completion.choices[0].message.content or ""
            except Exception as e:
                if not data_loader.metadata:
                    final_response = "I cannot find sufficient information in the uploaded document to answer this question."
                else:
                    final_response = f"Error calling LLM: {e}"

        if completion_id and self.is_stopped(completion_id):
            final_response = "[Response stopped by user]"

        contents = [
            {"contentType": "activityText", "content": "Analyzing the data and generating response..."},
            {"contentType": "text", "content": final_response},
        ]
        if data_context.get("sql") and not needs_chart:
            contents.insert(
                1,
                {
                    "contentType": "text",
                    "content": f"Executed SQL:\n```sql\n{data_context['sql']}\n```",
                },
            )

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
        openai_messages = self._build_openai_messages(messages, data_context)

        client = _get_openai_client()
        stream = client.chat.completions.create(
            model="datarobot-deployed-llm",
            messages=openai_messages,
            max_tokens=512,
            stream=True,
        )

        for chunk in stream:
            if completion_id and self.is_stopped(completion_id):
                yield "data: [DONE]\n\n"
                return
            if chunk.choices and chunk.choices[0].delta.content:
                yield f"data: {chunk.choices[0].delta.content}\n\n"
        yield "data: [DONE]\n\n"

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

        sql = generate_sql_from_query(query, data_loader.metadata)
        return {
            "has_data": True,
            "sql": sql,
            "table_name": data_loader.metadata["table_name"],
            "columns": data_loader.metadata["columns"],
            "row_count": data_loader.metadata["row_count"],
            "file_name": data_loader.metadata["file_name"],
        }

    def _build_openai_messages(
        self, messages: list[dict], data_context: dict
    ) -> list[dict]:
        openai_messages = [{"role": "system", "content": SYSTEM_PROMPT}]

        if data_context.get("has_data"):
            context_block = (
                f"Current file: {data_context['file_name']}\n"
                f"Columns: {', '.join(data_context['columns'])}\n"
                f"Row count: {data_context['row_count']}\n"
                f"Table: {data_context['table_name']}\n"
                f"SQL to answer query:\n{data_context['sql']}"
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
