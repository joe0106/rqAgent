from langchain_core.prompts import PromptTemplate
from langchain_google_genai import ChatGoogleGenerativeAI
from models.ReviewAction import ReviewAction

def create_base_llm():
    return ChatGoogleGenerativeAI(
        #model="gemini-3.5-flash",
        model="gemini-3.1-flash-lite",
        temperature=0.7,
        max_output_tokens=5000,
        model_kwargs={"stream_usage": True}
    )

def build_chain(prompt: str, llm):
    prompt = PromptTemplate.from_template(prompt)
    return prompt | llm

def build_structured_output_chain(prompt: str, llm):
    prompt = PromptTemplate.from_template(prompt)
    structured_llm = llm.with_structured_output(ReviewAction)
    return prompt | structured_llm