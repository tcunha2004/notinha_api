import os

from dotenv import load_dotenv
from langchain.chat_models import init_chat_model

load_dotenv()

# Same variable as the S3 client; the Lambda runtime sets it itself.
REGION = os.environ["AWS_REGION"]

LLM = init_chat_model(
    "global.anthropic.claude-sonnet-4-6",
    model_provider="bedrock_converse",
    region_name=REGION,
)

# Grouping product names into list items is a simple call: a smaller model is enough.
GROUPING_LLM = init_chat_model(
    "global.anthropic.claude-haiku-4-5-20251001-v1:0",
    model_provider="bedrock_converse",
    region_name=REGION,
)
