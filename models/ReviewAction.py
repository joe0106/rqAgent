from typing import Literal
from pydantic import BaseModel, Field

class ReviewAction(BaseModel):
    action: Literal["save_file", "improve_draft", "restart_draft", "ask_question", "redirect"] = Field(
        description="使用者在review階段要求的下一步動作"
    )

    reason: str = Field(
        default="",
        description="判斷此action的原因"
    )

    question: str | None = Field(
        default=None,
        description="action: ask時，使用者想要詢問的問題"
    )

    improvement_request: str | None = Field(
        default=None,
        description="action: improve時，使用者希望修改的內容"
    )

    filename: str | None = Field(
        default=None,
        description="action: save時，使用希望儲存的檔名"
    )