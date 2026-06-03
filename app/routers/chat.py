import uuid
from typing import Optional

from typing import Optional

from fastapi import APIRouter, HTTPException, Header, Depends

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


@router.post("/chat/completions", response_model=ChatCompletionResponse)
async def chat_completions(
    request: ChatCompletionRequest,
    authorization: str = Depends(verify_auth),
):
    completion_id = uuid.uuid4().hex
    llm_service.register_completion(completion_id)

    response = await llm_service.generate_response(
        messages=request.model_dump().get("messages", []),
        completion_id=completion_id,
    )

    return ChatCompletionResponse(
        completionId=response["completionId"],
        contents=[ContentItem(**c) for c in response["contents"]],
        inputTokens=response["inputTokens"],
        outputTokens=response["outputTokens"],
    )


@router.post("/chat/completions/{completion_id}/stop", response_model=StopResponse)
async def stop_completion(
    completion_id: str,
    authorization: str = Depends(verify_auth),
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



