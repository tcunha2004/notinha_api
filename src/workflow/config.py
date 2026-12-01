from langchain.chat_models import init_chat_model

LLM = init_chat_model(
    "global.anthropic.claude-sonnet-4-6",
    model_provider="bedrock_converse",
    region_name="sa-east-1",
)
