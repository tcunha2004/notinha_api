"""Settings of the receipt side (extraction workflow and the API's receipt routes).
The Lambda never imports this module, so it doesn't need these variables."""

import os

from dotenv import load_dotenv

load_dotenv()

AWS_REGION = os.environ["AWS_REGION"]
S3_BUCKET_NAME = os.environ["S3_BUCKET_NAME"]
TAVILY_API_KEY = os.getenv("TAVILY_API_KEY")  # unset = skip the store logo search
