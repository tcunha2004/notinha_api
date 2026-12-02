import os

from botocore.config import Config
from dotenv import load_dotenv
from langchain.chat_models import init_chat_model

load_dotenv()

# Same variable as the S3 client; the Lambda runtime sets it itself.
REGION = os.environ["AWS_REGION"]

# boto3's default is 60 s per try and several automatic retries:
# a throttled or hung Bedrock would keep the user waiting for minutes. Fail faster: one retry (max_attempts counts retries, so 2 tries).
BEDROCK_CONFIG = Config(
    connect_timeout=5,
    read_timeout=60,
    retries={"max_attempts": 1, "mode": "standard"},
)

LLM = init_chat_model(
    "global.anthropic.claude-sonnet-4-6",
    model_provider="bedrock_converse",
    region_name=REGION,
    config=BEDROCK_CONFIG,
)

# Grouping product names into list items is a simple call: a smaller model is enough.
GROUPING_LLM = init_chat_model(
    "global.anthropic.claude-haiku-4-5-20251001-v1:0",
    model_provider="bedrock_converse",
    region_name=REGION,
    config=BEDROCK_CONFIG,
)
