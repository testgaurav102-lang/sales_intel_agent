import uuid
from typing import Optional

from fastapi import APIRouter, HTTPException, Header, Depends
from fastapi.responses import StreamingResponse

from app.models.chat import (
    ChatCompletionRequest,
    ChatCompletionResponse,
    StopResponse,
    ErrorResponse,
    ContentItem,
)
from app.services.llm_service import llm_service

router = APIRouter()


def verify_auth(authorization: Optional[str] = Header(None)):
    if not authorization:
        raise HTTPException(status_code=401, detail="Missing authorization header")
    return authorization


@router.post("/chat/completions")
async def chat_completions(
    request: ChatCompletionRequest,
):
    completion_id = uuid.uuid4().hex
    llm_service.register_completion(completion_id)

    async def stream_response():
        async for chunk in llm_service.generate_streaming(
            messages=request.model_dump().get("messages", []),
            completion_id=completion_id,
        ):
            yield chunk

    return StreamingResponse(stream_response(), media_type="text/event-stream")


@router.post("/chat/completions/{completion_id}/stop", response_model=StopResponse)
async def stop_completion(
    completion_id: str,
):
    result = llm_service.stop_completion(completion_id)
    if not result["found"]:
        raise HTTPException(
            status_code=404,
            detail=ErrorResponse(
                error_code="COMPLETION_NOT_FOUND",
                error_message="The specified completion ID does not exist",
            ).model_dump(),
        )
    return StopResponse(
        completionId=completion_id,
        status="stopped",
        message="Chat completion successfully stopped",
    )



