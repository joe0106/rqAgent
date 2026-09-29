from pathlib import Path
from langchain_core.tools import tool

@tool
def save(md_content: str, filename: str) -> str:
    """將需求草稿儲存成 Markdown 檔案。"""
    path = Path(filename)
    if path.suffix.lower() != ".md":
        path = path.with_suffix(".md")
    path.write_text(md_content, encoding="utf-8")

    return f"需求草稿已成功存檔至: '{path}'"
    
tools = [save]