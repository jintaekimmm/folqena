"""
격리된 Garage S3에서 합성 파일·multipart·권한·재시작 후 checksum을 검사한다.

운영 호스트와 bucket을 거부하고 테스트 전용 object key만 생성하거나 삭제한다.
"""

import hashlib
import os
from contextlib import closing
from pathlib import Path

import boto3
import pytest
from botocore import UNSIGNED
from botocore.config import Config
from botocore.exceptions import ClientError
from mypy_boto3_s3.client import S3Client

pytestmark = pytest.mark.integration


def create_test_client(unsigned: bool = False) -> S3Client:
    """
    고정된 테스트 호스트·bucket을 검증하고 S3 path-style 클라이언트를 생성한다.

    :param unsigned: True이면 인증 없는 접근 거부 검사를 위해 요청에 서명하지 않는다.
    :return: 연결·읽기 제한 시간과 재시도 상한을 적용한 테스트 전용 클라이언트.
    :raises RuntimeError: 운영 대상 또는 예상하지 않은 테스트 포트가 지정된 경우.
    """

    if (
        os.environ.get("TEST_GARAGE_HOST") != "garage-test"
        or os.environ.get("TEST_S3_BUCKET") != "folqena-test-documents"
        or os.environ.get("TEST_GARAGE_S3_PORT") != "3900"
    ):
        raise RuntimeError("GARAGE_TEST_TARGET_REFUSED")

    return boto3.client(
        "s3",
        endpoint_url="http://garage-test:3900",
        region_name=os.environ["TEST_S3_REGION"],
        aws_access_key_id=os.environ["TEST_S3_ACCESS_KEY_ID"],
        aws_secret_access_key=os.environ["TEST_S3_SECRET_ACCESS_KEY"],
        config=Config(
            signature_version=UNSIGNED if unsigned else "s3v4",
            s3={"addressing_style": "path"},
            connect_timeout=5,
            read_timeout=20,
            retries={"total_max_attempts": 2, "mode": "standard"},
            request_checksum_calculation="when_required",
            response_checksum_validation="when_required",
        ),
    )


def test_object_roundtrip_permissions_and_logical_restore(tmp_path: Path) -> None:
    """
    한영 합성 파일의 업로드·조회·목록·삭제와 로컬 백업 파일의 논리 복원을 검사한다.

    익명 조회와 bucket 생성 거부를 확인한다.
    로컬 임시 파일 복원은 별도 장치 재해 복구 검사가 아니다.

    :param tmp_path: pytest가 제공한 테스트 전용 백업 파일 디렉터리.
    :return: 없음.
    """

    bucket = os.environ["TEST_S3_BUCKET"]
    key = "infra/roundtrip/synthetic.txt"
    restored_key = "infra/roundtrip/restored.txt"
    content = "합성 문서 storage roundtrip\n".encode()
    checksum = hashlib.sha256(content).hexdigest()

    with closing(create_test_client()) as client:
        client.put_object(Bucket=bucket, Key=key, Body=content, Metadata={"sha256": checksum})
        response = client.get_object(Bucket=bucket, Key=key)

        with response["Body"] as stream:
            downloaded = stream.read()

        assert hashlib.sha256(downloaded).hexdigest() == checksum
        assert client.head_object(Bucket=bucket, Key=key)["Metadata"]["sha256"] == checksum
        listed = client.list_objects_v2(Bucket=bucket, Prefix="infra/roundtrip/")
        assert key in [item["Key"] for item in listed.get("Contents", [])]

        with closing(create_test_client(unsigned=True)) as anonymous:
            with pytest.raises(ClientError) as denied:
                anonymous.get_object(Bucket=bucket, Key=key)

            assert denied.value.response["ResponseMetadata"]["HTTPStatusCode"] == 403

        with pytest.raises(ClientError) as denied_creation:
            client.create_bucket(Bucket="folqena-test-forbidden")

        assert denied_creation.value.response["ResponseMetadata"]["HTTPStatusCode"] == 403

        backup = tmp_path / "synthetic-backup.txt"
        backup.write_bytes(downloaded)
        client.delete_object(Bucket=bucket, Key=key)

        with pytest.raises(ClientError) as missing:
            client.head_object(Bucket=bucket, Key=key)

        assert missing.value.response["ResponseMetadata"]["HTTPStatusCode"] == 404
        client.put_object(Bucket=bucket, Key=restored_key, Body=backup.read_bytes())
        restored = client.get_object(Bucket=bucket, Key=restored_key)

        with restored["Body"] as stream:
            assert hashlib.sha256(stream.read()).hexdigest() == checksum

        client.delete_object(Bucket=bucket, Key=restored_key)


def test_multipart_complete_and_abort() -> None:
    """
    두 조각의 multipart 업로드·완료·checksum 조회 및 별도 업로드 취소를 확인한다.

    :return: 없음.
    """

    bucket = os.environ["TEST_S3_BUCKET"]
    key = "infra/multipart/synthetic.bin"
    parts = [b"a" * (5 * 1024 * 1024), b"b" * 65536]

    with closing(create_test_client()) as client:
        upload = client.create_multipart_upload(Bucket=bucket, Key=key)
        upload_id = upload["UploadId"]
        completed = False

        try:
            first = client.upload_part(
                Bucket=bucket, Key=key, UploadId=upload_id, PartNumber=1, Body=parts[0]
            )
            second = client.upload_part(
                Bucket=bucket, Key=key, UploadId=upload_id, PartNumber=2, Body=parts[1]
            )
            client.complete_multipart_upload(
                Bucket=bucket,
                Key=key,
                UploadId=upload_id,
                MultipartUpload={
                    "Parts": [
                        {"PartNumber": 1, "ETag": first["ETag"]},
                        {"PartNumber": 2, "ETag": second["ETag"]},
                    ]
                },
            )
            completed = True
            response = client.get_object(Bucket=bucket, Key=key)

            with response["Body"] as stream:
                assert (
                    hashlib.sha256(stream.read()).digest()
                    == hashlib.sha256(b"".join(parts)).digest()
                )
        finally:
            if not completed:
                client.abort_multipart_upload(Bucket=bucket, Key=key, UploadId=upload_id)

            client.delete_object(Bucket=bucket, Key=key)

        aborted = client.create_multipart_upload(Bucket=bucket, Key=key)
        client.abort_multipart_upload(Bucket=bucket, Key=key, UploadId=aborted["UploadId"])
        pending = client.list_multipart_uploads(Bucket=bucket, Prefix="infra/multipart/")
        assert not pending.get("Uploads")


def test_garage_persistence() -> None:
    """
    최초 실행에서 쓴 합성 파일을 Garage 재시작 후 다시 쓰지 않고 checksum으로 확인한다.

    :return: 없음.
    """

    bucket = os.environ["TEST_S3_BUCKET"]
    content = "재시작 후에도 유지할 합성 원본\n".encode()
    key = "infra/persistence/synthetic.txt"

    with closing(create_test_client()) as client:
        if os.environ.get("TEST_PERSISTENCE_PHASE", "create") == "create":
            client.put_object(Bucket=bucket, Key=key, Body=content)

        response = client.get_object(Bucket=bucket, Key=key)

        with response["Body"] as stream:
            assert hashlib.sha256(stream.read()).digest() == hashlib.sha256(content).digest()
