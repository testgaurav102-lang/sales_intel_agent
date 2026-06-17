import boto3
from app.config import settings

# S3 bucket name
BUCKET = 's3-ai-demo-bucket'

# Initialize S3 client
s3_client = boto3.client(
    "s3",
    aws_access_key_id=settings.aws_access_key_id,
    aws_secret_access_key=settings.aws_secret_access_key,
    region_name=settings.region_name or "ap-southeast-2"
)
